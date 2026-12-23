"""
compras.py — Registro de compras/gastos + control de stock (Ortodoncia Richard)

Módulo autocontenido (mismo patrón que stats.py / consentimientos.py). Guarda todo
en una base SQLite en el disco persistente de Render. A diferencia de los .json del
resto del proyecto, aquí hay relaciones reales (compras ↔ ítems ↔ productos ↔
proveedores ↔ movimientos de stock) que justifican una base de datos.

Ruta configurable por env COMPRAS_DB_PATH. Por defecto vive junto a la base de
pacientes (mismo disco persistente): .../compras.db

Roles de usuario:
  - admin    : todo (incluye categorías, proveedores, usuarios).
  - registro : ingresar compras, productos, proveedores, mover stock.
  - lectura  : solo ver (reportes, listados).

Fase 1: compras multi-ítem, proveedores, productos con buscador, categorías, usuarios.
Fase 2: movimientos de stock, escaneo (códigos), alertas de mínimo, cola de etiquetas,
        reportes + export Excel.
Fase 3 (futura): foto/PDF/XML → formulario (OCR enchufable), gastos fijos recurrentes.
"""

import os
import re
import math
import json
import sqlite3
import secrets
import hashlib
from pathlib import Path
from datetime import datetime, date, timedelta

import fechas
from texto import sin_tildes


def ahora_cl():
    """Hora actual en Chile (Render corre en UTC). Ver fechas.py."""
    return fechas.ahora_chile_aware()


def _hoy_cl():
    return ahora_cl().date().isoformat()


# El rol con `solo_operacion` (Inventario) ve en el Historial solo los últimos meses
# (pedido del usuario 2026-12-10): lo que necesita para el día a día, no años de gasto.
HISTORIAL_MESES_OPERACION = 2


def historial_desde_minimo(hoy=None):
    """'AAAA-MM-DD' de hace HISTORIAL_MESES_OPERACION meses (el 31 cae en el último día
    del mes si ese mes es más corto)."""
    import calendar
    a, m, d = (int(x) for x in (hoy or _hoy_cl()).split('-'))
    m -= HISTORIAL_MESES_OPERACION
    while m < 1:
        m += 12; a -= 1
    return f'{a:04d}-{m:02d}-{min(d, calendar.monthrange(a, m)[1]):02d}'


# La base vive junto al resto del estado persistente (patient_index.json, etc.).
_BASE_DIR = Path(os.environ.get('PATIENT_INDEX_PATH',
                                Path(__file__).parent / 'patient_index.json')).parent
DB_PATH = Path(os.environ.get('COMPRAS_DB_PATH', _BASE_DIR / 'compras.db'))

# Carpeta para las fotos de facturas/boletas (respaldo del documento).
FOTOS_DIR = Path(os.environ.get('COMPRAS_FOTOS_DIR', _BASE_DIR / 'compras_fotos'))

# Roles y sus capacidades. Modelo por CAPACIDADES (no una escala lineal), porque los
# roles nuevos no son subconjuntos limpios unos de otros (ej. 'escaner' escanea pero no
# ve; 'solicitante' ve y solicita pero no registra compras).
#   escanear     — registrar salidas de stock (escaneo).
#   stock        — ver productos, stock, alertas, resolver códigos.
#   compras_ver  — ver el detalle de una compra y su documento adjunto.
#   historial    — la pestaña Historial: la lista de TODAS las compras y abrir cualquiera.
#                  Inventario no la tiene (2026-10-01): solo abre las facturas que esperan
#                  sus productos («Por detallar»).
#   recurrentes  — la pestaña Recurrentes y crear/editar/cortar cargos mensuales.
#   reportes     — ver reportes de gasto y exportar.
#   pedir        — la pestaña «Pedir insumos»: pedir y ver lo propio, SIN precios.
#   solicitar    — crear solicitudes de compra y ver pendientes.
#   registrar    — ingresar compras/productos/proveedores/movimientos/códigos.
#   admin        — usuarios, categorías, borrar compras.
#   solo_operacion — RESTRICCIÓN (no permiso): este rol solo ve gastos de operación
#                    (insumos, materiales, reparaciones). Nunca ve sueldos, honorarios,
#                    impuestos ni seguros. Se aplica filtrando por categorias.ambito.
# El acceso al sitio de TAREAS (/tareas) NO sale de este rol: se asigna por separado en
# `usuarios.rol_tareas` (ver ROLES_TAREAS y caps_de). Así una persona puede ser rol
# Inventario en Compras y solo "personal" en Tareas, o no tener Compras y administrar Tareas.
ROLES = ('admin', 'registro', 'inventario', 'solicitante', 'pedidos', 'lectura', 'escaner', 'equipo')
CAPS = {
    'admin':       {'escanear', 'stock', 'compras_ver', 'historial', 'editar_compras',
                    'recurrentes', 'reportes', 'pedir', 'solicitar', 'registrar', 'admin'},
    'registro':    {'escanear', 'stock', 'compras_ver', 'historial', 'editar_compras',
                    'recurrentes', 'reportes', 'pedir', 'solicitar', 'registrar'},
    # Inventario ve el Historial SOLO de lo operativo (`solo_operacion` lo filtra en el
    # servidor: nada de sueldos, PreviRed, SII ni proveedores 🔒) y no edita compras.
    'inventario':  {'escanear', 'stock', 'compras_ver', 'historial', 'pedir', 'solicitar',
                    'registrar', 'solo_operacion'},
    'solicitante': {'escanear', 'stock', 'compras_ver', 'historial', 'pedir', 'solicitar'},
    # El personal que solo pide insumos: nada de precios, historial ni pedidos ajenos.
    'pedidos':     {'pedir'},
    'lectura':     {'stock', 'compras_ver', 'historial', 'reportes'},
    'escaner':     {'escanear'},
    # Sin acceso a Compras (personal que solo usa Tareas). El nombre interno se mantiene
    # por compatibilidad con los usuarios ya creados.
    'equipo':      set(),
}
# Acceso al sitio de Tareas, independiente del rol de Compras.
#   ''        — no entra a Tareas.
#   personal  — ve y hace las tareas de su puesto.
#   admin     — además arma la propuesta, plantillas, encargos y personas.
ROLES_TAREAS = ('', 'personal', 'admin')
ROLES_TAREAS_LABEL = {'': 'Sin acceso', 'personal': 'Personal', 'admin': 'Administrador'}


def caps_de(u):
    """Capacidades efectivas de un usuario: las de su rol de Compras + las de Tareas."""
    caps = set(CAPS.get((u or {}).get('rol'), set()))
    rt = (u or {}).get('rol_tareas') or ''
    if rt in ('personal', 'admin'):
        caps.add('tareas')
    if rt == 'admin':
        caps.add('tareas_admin')
    return caps
# Puesto de trabajo (para la bolsa de tareas). Independiente del ROL: Ana María es
# rol Inventario y puesto asistente de ortodoncia. '' = no participa en tareas.
PUESTOS = ('secretaria', 'asistente_orto', 'asistente_vial', 'aseo')
PUESTOS_LABEL = {'secretaria': 'Recepción', 'asistente_orto': 'Asistente de ortodoncia',
                 'asistente_vial': 'Asistente Dr. Vial', 'aseo': 'Aseo'}
# Etiquetas legibles para el panel de usuarios.
ROLES_LABEL = {
    'admin': 'Administrador (todo)',
    'registro': 'Registro (ingresa compras y stock)',
    'inventario': 'Inventario (stock e insumos; sin sueldos ni reportes)',
    'solicitante': 'Solicitante (ve, escanea, pide compras)',
    'pedidos': 'Pide insumos (solo pide y ve lo suyo, sin precios)',
    'lectura': 'Lectura (solo ver)',
    'escaner': 'Escáner (solo escanear salidas)',
    'equipo': 'Sin acceso a Compras',
}

# Ámbito de cada categoría de gasto. Separa lo OPERATIVO de la clínica (insumos,
# materiales, reparaciones — lo que le interesa a inventario) de lo ADMINISTRATIVO
# (sueldos, honorarios, impuestos, seguros — información sensible de la empresa).
AMBITOS = ('operacion', 'administracion')
AMBITO_POR_DEFECTO = {
    'INSUMOS GENERALES': 'operacion',
    'INSUMOS - ORTODONCIA': 'operacion',
    'INSUMOS - ALINEADORES Y DIGITAL': 'operacion',
    'REPARACIONES': 'operacion',
    'SERVICIOS': 'operacion',
    'SUELDOS Y LEYES SOCIALES': 'administracion',
    'IMPUESTOS Y TESORERÍA': 'administracion',
    'IMPUESTOS Y TESORERIA': 'administracion',
    'SEGUROS': 'administracion',
    'GASTOS COMUNES': 'administracion',
    'OTROS': 'administracion',
}


def tiene_cap(rol, cap):
    return cap in CAPS.get(rol, set())


# fijo = mismo monto siempre (arriendo). variable = compras que cambian (insumos).
# recurrente = se repite mes a mes (suscripciones: Google Workspace, Render, etc.).
TIPOS_GASTO = ('fijo', 'variable', 'recurrente')
TIPOS_DOC = ('factura', 'boleta', 'otro')
FORMAS_PAGO = ('efectivo', 'transferencia', 'debito', 'credito', 'cheque', 'otro')
# Tarjetas de crédito por separado, para poder cuadrar cada una contra su cartola
# (2026-09-30). 'credito' queda solo para las compras antiguas, que no dicen con qué
# tarjeta se pagaron: ya no se ofrece al registrar.
TARJETAS_CREDITO = {
    'tc_oficina_ods': 'T. Crédito Oficina ODS',
    'tc_oficina_row': 'T. Crédito Oficina ROW',
    'tc_oficina_adv': 'T. Crédito Oficina ADV',
    'tc_personal_ods': 'T. Crédito Personal ODS',
    'tc_personal_row': 'T. Crédito Personal ROW',
    'tc_personal_adv': 'T. Crédito Personal ADV',
    'tc_otro': 'T. Crédito Otro',
}
FORMAS_PAGO_LABEL = {
    'transferencia': 'Transferencia', 'efectivo': 'Efectivo', 'debito': 'Débito',
    **TARJETAS_CREDITO,
    'credito': 'T. Crédito (sin especificar)',
    'cheque': 'Cheque', 'otro': 'Otro',
}
FORMAS_PAGO = tuple(FORMAS_PAGO_LABEL)
UNIDADES = ('unidad', 'caja', 'paquete', 'litro', 'kilo', 'metro', 'par', 'set')

SESION_DIAS = 30            # validez de una sesión de login
PBKDF2_ITER = 200_000      # iteraciones para el hash de contraseña


# ── Conexión ────────────────────────────────────────────────────────────────

def _conn():
    """Abre una conexión nueva por llamada (volumen bajo — es seguro y simple).
    WAL permite lecturas concurrentes con una escritura; timeout evita 'database
    is locked' bajo los workers de gunicorn."""
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(DB_PATH), timeout=15)
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA journal_mode=WAL')
    con.execute('PRAGMA foreign_keys=ON')
    return con


def init_db():
    """Crea el esquema si no existe. Idempotente — se puede llamar en cada arranque."""
    con = _conn()
    try:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS usuarios (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            email         TEXT UNIQUE NOT NULL,
            nombre        TEXT NOT NULL,
            rol           TEXT NOT NULL DEFAULT 'registro',
            password_hash TEXT NOT NULL,
            salt          TEXT NOT NULL,
            activo        INTEGER NOT NULL DEFAULT 1,
            creado        TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS sesiones (
            token      TEXT PRIMARY KEY,
            usuario_id INTEGER NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
            expira     TEXT NOT NULL,
            creado     TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS categorias (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            nombre    TEXT NOT NULL,
            archivada INTEGER NOT NULL DEFAULT 0,
            creado    TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS proveedores (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            nombre    TEXT NOT NULL,
            rut       TEXT,
            contacto  TEXT,
            notas     TEXT,
            archivado INTEGER NOT NULL DEFAULT 0,
            creado    TEXT NOT NULL,
            confidencial INTEGER NOT NULL DEFAULT 0   -- ver _migrar / listar_compras
        );

        CREATE TABLE IF NOT EXISTS productos (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            nombre        TEXT NOT NULL,
            categoria_prod TEXT,
            unidad        TEXT NOT NULL DEFAULT 'unidad',
            marca         TEXT,                 -- última marca comprada (referencial)
            stock_actual  REAL NOT NULL DEFAULT 0,
            stock_minimo  REAL NOT NULL DEFAULT 0,
            notas         TEXT,
            archivado     INTEGER NOT NULL DEFAULT 0,
            creado        TEXT NOT NULL
        );

        -- Un producto puede tener varios códigos (barras del fabricante, QR del
        -- fabricante, y/o uno propio impreso). Cualquiera resuelve al mismo producto.
        CREATE TABLE IF NOT EXISTS codigos_producto (
            codigo      TEXT PRIMARY KEY,
            producto_id INTEGER NOT NULL REFERENCES productos(id) ON DELETE CASCADE,
            origen      TEXT NOT NULL DEFAULT 'fabricante',  -- fabricante | propio
            creado      TEXT NOT NULL
        );

        -- Cargos recurrentes (suscripciones): la PLANTILLA de un gasto que se repite
        -- cada mes (Google Workspace, Render, arriendo). El barrido diario genera la
        -- 'compra' del mes cuando llega el día de cobro. 'cortar' = activa=0, deja de
        -- generarse pero el historial de compras ya generadas queda intacto.
        CREATE TABLE IF NOT EXISTS suscripciones (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            nombre           TEXT NOT NULL,
            proveedor_id     INTEGER REFERENCES proveedores(id),
            categoria_id     INTEGER REFERENCES categorias(id),
            monto            REAL NOT NULL,
            moneda           TEXT NOT NULL DEFAULT 'CLP',
            tipo_cambio      REAL NOT NULL DEFAULT 1,
            forma_pago       TEXT,
            dia_mes          INTEGER NOT NULL,       -- 1-31 (se ajusta a meses cortos)
            fecha_inicio     TEXT NOT NULL,
            fecha_fin        TEXT,                   -- NULL = indefinido
            activa           INTEGER NOT NULL DEFAULT 1,
            notas            TEXT,
            ultima_generada  TEXT,                   -- 'YYYY-MM' del último mes ya cobrado
            usuario_id       INTEGER REFERENCES usuarios(id),
            creado           TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS compras (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            fecha        TEXT NOT NULL,          -- fecha de compra (YYYY-MM-DD)
            proveedor_id INTEGER REFERENCES proveedores(id),
            tipo_doc     TEXT,                   -- factura | boleta | otro
            nro_doc      TEXT,
            forma_pago   TEXT,
            tipo_gasto   TEXT NOT NULL DEFAULT 'variable',  -- fijo | variable | recurrente
            categoria_id INTEGER REFERENCES categorias(id),
            moneda       TEXT NOT NULL DEFAULT 'CLP',        -- CLP | USD
            tipo_cambio  REAL NOT NULL DEFAULT 1,            -- CLP por 1 unidad de moneda
            costo_despacho    REAL NOT NULL DEFAULT 0,       -- flete/envío (en la moneda de la compra)
            costo_importacion REAL NOT NULL DEFAULT 0,       -- aduana/courier (SIEMPRE en CLP; llega después)
            total        REAL NOT NULL DEFAULT 0,            -- total en la moneda de la compra (ítems+despacho)
            total_clp    REAL NOT NULL DEFAULT 0,            -- total convertido a CLP (para reportes)
            foto_path    TEXT,
            notas        TEXT,
            suscripcion_id INTEGER REFERENCES suscripciones(id),  -- si nació de un cargo recurrente
            usuario_id   INTEGER REFERENCES usuarios(id),
            creado       TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS compra_items (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            compra_id       INTEGER NOT NULL REFERENCES compras(id) ON DELETE CASCADE,
            producto_id     INTEGER REFERENCES productos(id),
            marca           TEXT,               -- marca comprada en ESTA compra
            cantidad        REAL NOT NULL,
            precio_unitario REAL NOT NULL,
            subtotal        REAL NOT NULL
        );

        -- Libro mayor de stock: cada entrada (compra) y salida (consumo) queda acá.
        CREATE TABLE IF NOT EXISTS movimientos_stock (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            producto_id INTEGER NOT NULL REFERENCES productos(id) ON DELETE CASCADE,
            tipo        TEXT NOT NULL,     -- entrada | salida | ajuste
            cantidad    REAL NOT NULL,     -- siempre positiva; el 'tipo' da el signo
            motivo      TEXT,
            compra_id   INTEGER REFERENCES compras(id),
            usuario_id  INTEGER REFERENCES usuarios(id),
            creado      TEXT NOT NULL
        );

        -- Cola de etiquetas para el agente de impresión (PC de la clínica).
        CREATE TABLE IF NOT EXISTS cola_impresion (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            producto_id INTEGER NOT NULL REFERENCES productos(id) ON DELETE CASCADE,
            codigo      TEXT NOT NULL,
            cantidad    INTEGER NOT NULL DEFAULT 1,
            estado      TEXT NOT NULL DEFAULT 'pendiente',  -- pendiente | impreso | error
            creado      TEXT NOT NULL,
            procesado   TEXT
        );

        -- Hojas de stickers (impresora común en vez de térmica). Una sola hoja
        -- 'abierta' a la vez; 'usadas' = posiciones ya gastadas, JSON [0..N-1],
        -- numeradas de izquierda a derecha y de arriba a abajo.
        CREATE TABLE IF NOT EXISTS hojas_etiquetas (
            id      INTEGER PRIMARY KEY AUTOINCREMENT,
            usadas  TEXT NOT NULL DEFAULT '[]',
            abierta INTEGER NOT NULL DEFAULT 1,
            creado  TEXT NOT NULL,
            cerrada TEXT
        );

        -- Formato de la hoja de stickers + calibración de la impresora (una fila).
        CREATE TABLE IF NOT EXISTS etiquetas_config (
            id    INTEGER PRIMARY KEY CHECK (id = 1),
            datos TEXT NOT NULL
        );

        -- Solicitudes de compra: lo que un encargado pide comprar. Cada fila = un
        -- producto pendiente. Al hacerse una compra de ese producto, se marca 'comprado'.
        CREATE TABLE IF NOT EXISTS pendientes_compra (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            producto_id       INTEGER NOT NULL REFERENCES productos(id) ON DELETE CASCADE,
            cantidad_sugerida REAL NOT NULL DEFAULT 0,
            motivo            TEXT,          -- manual | stock_bajo | reposicion
            nota              TEXT,
            estado            TEXT NOT NULL DEFAULT 'pendiente',  -- pendiente | pedido | comprado | cancelado
            solicitado_por    INTEGER REFERENCES usuarios(id),
            creado            TEXT NOT NULL,
            resuelto          TEXT,
            compra_id         INTEGER REFERENCES compras(id)
        );

        """)
        # Las migraciones van ANTES de los indices: en una base creada antes de una
        # feature, las columnas nuevas todavia no existen (CREATE TABLE IF NOT EXISTS
        # no las agrega) y un CREATE INDEX sobre una columna faltante aborta el
        # executescript entero, dejando la base a medio migrar.
        _migrar(con)
        con.executescript("""
        CREATE INDEX IF NOT EXISTS ix_pend_producto ON pendientes_compra(producto_id);
        CREATE INDEX IF NOT EXISTS ix_pend_estado   ON pendientes_compra(estado);
        CREATE INDEX IF NOT EXISTS ix_pper_pend     ON pedidos_personas(pendiente_id);
        CREATE INDEX IF NOT EXISTS ix_pper_usuario  ON pedidos_personas(usuario_id);
        CREATE INDEX IF NOT EXISTS ix_sus_activa    ON suscripciones(activa);
        CREATE INDEX IF NOT EXISTS ix_compras_sus   ON compras(suscripcion_id);
        CREATE INDEX IF NOT EXISTS ix_items_compra   ON compra_items(compra_id);
        CREATE INDEX IF NOT EXISTS ix_items_producto ON compra_items(producto_id);
        CREATE INDEX IF NOT EXISTS ix_mov_producto   ON movimientos_stock(producto_id);
        CREATE INDEX IF NOT EXISTS ix_compras_fecha  ON compras(fecha);
        CREATE INDEX IF NOT EXISTS ix_cod_producto   ON codigos_producto(producto_id);
        """)
        con.commit()
    finally:
        con.close()


def _migrar(con):
    """Migraciones idempotentes para bases ya creadas (CREATE TABLE IF NOT EXISTS no
    agrega columnas a tablas existentes). Agrega columnas nuevas si faltan."""
    def _cols(tabla):
        return {r['name'] for r in con.execute(f'PRAGMA table_info({tabla})')}
    # Puesto de trabajo para la bolsa de tareas (2026-10-14). Ver PUESTOS.
    if 'puesto' not in _cols('usuarios'):
        con.execute("ALTER TABLE usuarios ADD COLUMN puesto TEXT NOT NULL DEFAULT ''")
    # Rol en Tareas, separado del de Compras (2026-10-14). Backfill con lo que regía
    # antes: un admin de Compras administraba Tareas y quien tenía puesto era personal.
    if 'rol_tareas' not in _cols('usuarios'):
        con.execute("ALTER TABLE usuarios ADD COLUMN rol_tareas TEXT NOT NULL DEFAULT ''")
        con.execute("UPDATE usuarios SET rol_tareas='admin' WHERE rol='admin'")
        con.execute("UPDATE usuarios SET rol_tareas='personal' WHERE rol_tareas='' AND puesto!=''")
    # Proveedor CONFIDENCIAL (2026-09-30): sus pagos no los ve el rol con
    # `solo_operacion`, aunque se anoten en una categoría de operación. La categoría
    # sola no alcanzaba: el Dr. Labraña es un servicio externo (va en «Servicios»,
    # operación) y aun así su pago no lo debe ver quien lleva el inventario.
    if 'confidencial' not in _cols('proveedores'):
        con.execute('ALTER TABLE proveedores ADD COLUMN confidencial INTEGER NOT NULL DEFAULT 0')
    # Pedidos (2026-12-23, ver pedidos.py): por dónde se le pide a cada proveedor, el
    # estado 'pedido' de una solicitud y el enlace con que cada proveedor vende algo.
    for col in ('email_pedido', 'whatsapp_pedido', 'web_pedido'):
        if col not in _cols('proveedores'):
            con.execute(f'ALTER TABLE proveedores ADD COLUMN {col} TEXT')
    for col, ddl in (
        ('proveedor_id', 'INTEGER REFERENCES proveedores(id) ON DELETE SET NULL'),
        ('pedido_en', 'TEXT'),
        ('pedido_por', 'INTEGER REFERENCES usuarios(id) ON DELETE SET NULL'),
    ):
        if col not in _cols('pendientes_compra'):
            con.execute(f'ALTER TABLE pendientes_compra ADD COLUMN {col} {ddl}')
    con.execute("""
        CREATE TABLE IF NOT EXISTS producto_proveedor (
            producto_id  INTEGER NOT NULL REFERENCES productos(id) ON DELETE CASCADE,
            proveedor_id INTEGER NOT NULL REFERENCES proveedores(id) ON DELETE CASCADE,
            url          TEXT,
            codigo       TEXT,
            PRIMARY KEY (producto_id, proveedor_id)
        )""")
    # QR de «Pedir insumos»: una sesión sin vencimiento que solo sirve para pedir.
    if 'qr' not in _cols('sesiones'):
        con.execute('ALTER TABLE sesiones ADD COLUMN qr INTEGER NOT NULL DEFAULT 0')
    # Quién pidió qué (2026-12-23): varias personas pueden pedir el mismo insumo. La fila
    # de pendientes_compra es LO QUE SE COMPRA; cada línea de acá, lo que pidió una persona.
    # cantidad NULL = «queda poco, que decida quien compra». pendiente_id NULL = algo que no
    # está en el catálogo (texto y foto), a la espera de que alguien lo asocie.
    if 'sin_cantidad' not in _cols('pendientes_compra'):
        con.execute('ALTER TABLE pendientes_compra ADD COLUMN sin_cantidad INTEGER NOT NULL DEFAULT 0')
    if not _cols('pedidos_personas'):
        con.execute("""
            CREATE TABLE pedidos_personas (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                pendiente_id INTEGER REFERENCES pendientes_compra(id) ON DELETE CASCADE,
                usuario_id   INTEGER REFERENCES usuarios(id) ON DELETE SET NULL,
                cantidad     REAL,
                urgente      INTEGER NOT NULL DEFAULT 0,
                nota         TEXT,
                texto        TEXT,
                foto         TEXT,
                descartado   TEXT,                         -- motivo, si no se comprará
                anulado      INTEGER NOT NULL DEFAULT 0,   -- lo retiró quien lo pidió
                creado       TEXT NOT NULL
            )""")
        # Lo que ya estaba pedido antes de existir esta tabla conserva a su solicitante.
        con.execute("""
            INSERT INTO pedidos_personas(pendiente_id,usuario_id,cantidad,nota,creado)
            SELECT id,solicitado_por,cantidad_sugerida,nota,creado FROM pendientes_compra
            WHERE estado IN ('pendiente','pedido')""")
    if 'marca' not in _cols('productos'):
        con.execute('ALTER TABLE productos ADD COLUMN marca TEXT')
    if 'marca' not in _cols('compra_items'):
        con.execute('ALTER TABLE compra_items ADD COLUMN marca TEXT')
    # Compra por paquetes (2026-11-05): el mismo producto llega en paquetes de 10 o de 30.
    # El stock y el precio se guardan SIEMPRE por unidad; el paquete solo recuerda cómo
    # vino esa compra. NULL = compra por unidad, como siempre.
    icol = _cols('compra_items')
    for col in ('paquetes', 'por_paquete'):
        if col not in icol:
            con.execute(f'ALTER TABLE compra_items ADD COLUMN {col} REAL')
    if 'por_paquete' not in _cols('productos'):
        con.execute('ALTER TABLE productos ADD COLUMN por_paquete REAL')   # último tamaño usado
    ccol = _cols('compras')
    for col, ddl in (
        ('moneda', "ALTER TABLE compras ADD COLUMN moneda TEXT NOT NULL DEFAULT 'CLP'"),
        ('tipo_cambio', 'ALTER TABLE compras ADD COLUMN tipo_cambio REAL NOT NULL DEFAULT 1'),
        ('costo_despacho', 'ALTER TABLE compras ADD COLUMN costo_despacho REAL NOT NULL DEFAULT 0'),
        ('costo_importacion', 'ALTER TABLE compras ADD COLUMN costo_importacion REAL NOT NULL DEFAULT 0'),
        ('total_clp', 'ALTER TABLE compras ADD COLUMN total_clp REAL NOT NULL DEFAULT 0'),
    ):
        if col not in ccol:
            con.execute(ddl)
    # Backfill: para compras previas (CLP), el total_clp es igual al total.
    if 'total_clp' not in ccol:
        con.execute('UPDATE compras SET total_clp=total WHERE total_clp=0')
    if 'suscripcion_id' not in ccol:
        con.execute('ALTER TABLE compras ADD COLUMN suscripcion_id INTEGER REFERENCES suscripciones(id)')
    # Pago en cuotas o cheques (2026-10-28): el gasto se reparte en N meses desde
    # `cuota_inicio` (AAAA-MM). 1 = pago único (todo en el mes de la compra).
    for col, ddl in (
        ('cuotas', 'ALTER TABLE compras ADD COLUMN cuotas INTEGER NOT NULL DEFAULT 1'),
        ('cuota_inicio', 'ALTER TABLE compras ADD COLUMN cuota_inicio TEXT'),
    ):
        if col not in ccol:
            con.execute(ddl)
    # Factura en dos manos (2026-10-01): una persona ingresa la factura (total, forma de
    # pago) y otra los productos. NULL = compra normal · 'pendiente' · 'completo'.
    for col, ddl in (
        ('detalle_estado', 'ALTER TABLE compras ADD COLUMN detalle_estado TEXT'),
        ('detalle_nota', 'ALTER TABLE compras ADD COLUMN detalle_nota TEXT'),
        ('detallado_por', 'ALTER TABLE compras ADD COLUMN detallado_por INTEGER REFERENCES usuarios(id)'),
        ('detallado_en', 'ALTER TABLE compras ADD COLUMN detallado_en TEXT'),
    ):
        if col not in ccol:
            con.execute(ddl)
    # Naturaleza de la compra (2026-10-01): no todo lo que sale de la cuenta es un gasto
    # del mes. Una inversión (un sillón dental), un ahorro o una compra anotada dos veces
    # (los dos Excel que se llevaron en paralelo) hundían el margen. Se MARCA, no se
    # borra: la compra sigue en el historial y la marca se puede deshacer.
    for col, ddl in (
        ('naturaleza', "ALTER TABLE compras ADD COLUMN naturaleza TEXT NOT NULL DEFAULT 'gasto'"),
        ('naturaleza_nota', 'ALTER TABLE compras ADD COLUMN naturaleza_nota TEXT'),
        # Gastos fijos del mes: a qué gasto fijo y a qué MES corresponde un pago (el
        # arriendo de junio puede pagarse en julio).
        ('obligatorio_id', 'ALTER TABLE compras ADD COLUMN obligatorio_id INTEGER'),
        ('periodo', 'ALTER TABLE compras ADD COLUMN periodo TEXT'),
    ):
        if col not in _cols('compras'):
            con.execute(ddl)
    con.execute("""
        CREATE TABLE IF NOT EXISTS gastos_obligatorios (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            nombre       TEXT NOT NULL,
            proveedor_id INTEGER REFERENCES proveedores(id),
            categoria_id INTEGER REFERENCES categorias(id),
            monto_ref    REAL NOT NULL DEFAULT 0,
            desde        TEXT NOT NULL,            -- YYYY-MM: primer mes que se exige
            activo       INTEGER NOT NULL DEFAULT 1,
            notas        TEXT,
            creado       TEXT NOT NULL
        )""")
    con.execute("""
        CREATE TABLE IF NOT EXISTS obligatorios_omitidos (
            obligatorio_id INTEGER NOT NULL REFERENCES gastos_obligatorios(id) ON DELETE CASCADE,
            periodo        TEXT NOT NULL,
            nota           TEXT,
            usuario_id     INTEGER REFERENCES usuarios(id) ON DELETE SET NULL,
            creado         TEXT NOT NULL,
            PRIMARY KEY (obligatorio_id, periodo)
        )""")
    # Ámbito de la categoría (operacion | administracion) para separar los gastos de
    # insumos/materiales de los de sueldos/impuestos, y poder ocultarle estos últimos
    # al rol 'inventario'. Backfill por nombre conocido; el resto queda 'operacion'.
    if 'ambito' not in _cols('categorias'):
        con.execute("ALTER TABLE categorias ADD COLUMN ambito TEXT NOT NULL DEFAULT 'operacion'")
        for r in con.execute('SELECT id, nombre FROM categorias').fetchall():
            amb = AMBITO_POR_DEFECTO.get(' '.join((r['nombre'] or '').strip().upper().split()))
            if amb:
                con.execute('UPDATE categorias SET ambito=? WHERE id=?', (amb, r['id']))


# ── Utilidades ────────────────────────────────────────────────────────────────

def _row(r):
    return dict(r) if r is not None else None


def _rows(rs):
    return [dict(r) for r in rs]


def _norm(s):
    return (s or '').strip()


def _fmt_cant(n):
    """Cantidad legible: 12 en vez de 12.0, pero conserva los decimales si los tiene."""
    try:
        f = float(n)
    except (TypeError, ValueError):
        return str(n)
    return str(int(f)) if f == int(f) else f'{f:g}'


# ══════════════════════════════════════════════════════════════════════════════
# USUARIOS Y SESIONES
# ══════════════════════════════════════════════════════════════════════════════

def _hash_password(password, salt=None):
    salt = salt or secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'),
                            salt.encode('utf-8'), PBKDF2_ITER)
    return h.hex(), salt


def contar_usuarios():
    con = _conn()
    try:
        return con.execute('SELECT COUNT(*) AS n FROM usuarios').fetchone()['n']
    finally:
        con.close()


def crear_usuario(email, nombre, password, rol='registro', puesto='', rol_tareas=''):
    """'email' es en realidad el NOMBRE DE USUARIO para entrar: puede ser un correo o
    un identificador simple ('maria', 'recepcion2'). La columna se sigue llamando
    'email' por compatibilidad con las bases ya creadas."""
    usuario = _norm(email).lower()
    nombre = _norm(nombre)
    if not usuario or len(usuario) < 3:
        raise ValueError('El nombre de usuario debe tener al menos 3 caracteres')
    if ' ' in usuario:
        raise ValueError('El nombre de usuario no puede tener espacios')
    if not nombre:
        raise ValueError('Falta el nombre')
    if not password or len(password) < 6:
        raise ValueError('La contraseña debe tener al menos 6 caracteres')
    if rol not in ROLES:
        raise ValueError('Rol inválido')
    puesto = _validar_puesto(puesto)
    if rol_tareas not in ROLES_TAREAS:
        raise ValueError('Rol de Tareas inválido')
    ph, salt = _hash_password(password)
    con = _conn()
    try:
        cur = con.execute(
            'INSERT INTO usuarios(email,nombre,rol,password_hash,salt,activo,creado,puesto,rol_tareas) '
            'VALUES(?,?,?,?,?,1,?,?,?)',
            (usuario, nombre, rol, ph, salt, ahora_cl().isoformat(timespec='seconds'), puesto,
             rol_tareas))
        con.commit()
        return cur.lastrowid
    except sqlite3.IntegrityError:
        raise ValueError('Ya existe un usuario con ese nombre de usuario')
    finally:
        con.close()


def _validar_puesto(puesto):
    puesto = (puesto or '').strip()
    if puesto and puesto not in PUESTOS:
        raise ValueError('Puesto inválido')
    return puesto


def eliminar_usuario(usuario_id, actor_id=None):
    """Borra un usuario. El historial que creó (compras, movimientos, solicitudes) se
    conserva, solo se desvincula (usuario_id=NULL) — si no, la FK impediría el borrado
    y se perdería trazabilidad. No permite borrarse a sí mismo ni dejar el sistema sin
    ningún administrador activo."""
    usuario_id = int(usuario_id)
    if actor_id is not None and int(actor_id) == usuario_id:
        raise ValueError('No puedes eliminar tu propio usuario')
    con = _conn()
    try:
        u = con.execute('SELECT rol FROM usuarios WHERE id=?', (usuario_id,)).fetchone()
        if not u:
            raise ValueError('Usuario no encontrado')
        if u['rol'] == 'admin':
            otros = con.execute("SELECT COUNT(*) AS n FROM usuarios "
                                "WHERE rol='admin' AND activo=1 AND id!=?",
                                (usuario_id,)).fetchone()['n']
            if otros == 0:
                raise ValueError('Es el único administrador activo: crea otro antes de eliminarlo')
        con.execute('UPDATE compras SET usuario_id=NULL WHERE usuario_id=?', (usuario_id,))
        con.execute('UPDATE compras SET detallado_por=NULL WHERE detallado_por=?', (usuario_id,))
        con.execute('UPDATE movimientos_stock SET usuario_id=NULL WHERE usuario_id=?', (usuario_id,))
        con.execute('UPDATE pendientes_compra SET solicitado_por=NULL WHERE solicitado_por=?', (usuario_id,))
        con.execute('UPDATE suscripciones SET usuario_id=NULL WHERE usuario_id=?', (usuario_id,))
        # Tareas: el registro de quién hizo qué se conserva sin el vínculo (tareas.py).
        for col in ('asignada_a', 'tomada_por', 'hecha_por', 'creada_por'):
            try:
                con.execute(f'UPDATE tareas SET {col}=NULL WHERE {col}=?', (usuario_id,))
            except sqlite3.OperationalError:
                pass   # la tabla aún no existe (tareas.init_db no ha corrido)
        con.execute('DELETE FROM sesiones WHERE usuario_id=?', (usuario_id,))
        con.execute('DELETE FROM usuarios WHERE id=?', (usuario_id,))
        con.commit()
    finally:
        con.close()


def verificar_login(email, password):
    """Devuelve el dict del usuario si las credenciales son válidas, o None."""
    email = _norm(email).lower()
    con = _conn()
    try:
        u = con.execute('SELECT * FROM usuarios WHERE email=? AND activo=1',
                        (email,)).fetchone()
    finally:
        con.close()
    if not u:
        return None
    calc, _ = _hash_password(password, u['salt'])
    if not secrets.compare_digest(calc, u['password_hash']):
        return None
    return {'id': u['id'], 'email': u['email'], 'nombre': u['nombre'], 'rol': u['rol'],
            'puesto': u['puesto'] or '', 'rol_tareas': u['rol_tareas'] or ''}


def crear_sesion(usuario_id):
    token = secrets.token_urlsafe(32)
    ahora = ahora_cl()
    con = _conn()
    try:
        con.execute('INSERT INTO sesiones(token,usuario_id,expira,creado) VALUES(?,?,?,?)',
                    (token, usuario_id,
                     (ahora + timedelta(days=SESION_DIAS)).isoformat(timespec='seconds'),
                     ahora.isoformat(timespec='seconds')))
        con.commit()
    finally:
        con.close()
    return token


def usuario_por_sesion(token):
    """Devuelve {id,email,nombre,rol} del usuario dueño de la sesión, o None si el
    token no existe o venció."""
    if not token:
        return None
    con = _conn()
    try:
        r = con.execute(
            'SELECT u.id,u.email,u.nombre,u.rol,u.puesto,u.rol_tareas,s.expira,s.qr '
            'FROM sesiones s JOIN usuarios u ON u.id=s.usuario_id '
            'WHERE s.token=? AND u.activo=1', (token,)).fetchone()
    finally:
        con.close()
    if not r:
        return None
    if r['expira'] < ahora_cl().isoformat(timespec='seconds'):
        cerrar_sesion(token)
        return None
    if r['qr'] and r['rol'] != 'pedidos':
        return None          # si a la cuenta le dan otro rol, el papel pegado no lo hereda
    return {'id': r['id'], 'email': r['email'], 'nombre': r['nombre'], 'rol': r['rol'],
            'puesto': r['puesto'] or '', 'rol_tareas': '' if r['qr'] else r['rol_tareas'] or ''}


def cerrar_sesion(token):
    con = _conn()
    try:
        # Un QR impreso no se cierra desde un celular: lo anula un administrador.
        con.execute('DELETE FROM sesiones WHERE token=? AND qr=0', (token,))
        con.commit()
    finally:
        con.close()


def listar_qr_pedir():
    """Las cuentas que solo piden insumos, con el token de su QR (None si no tienen)."""
    con = _conn()
    try:
        return _rows(con.execute(
            "SELECT u.id, u.nombre, s.token FROM usuarios u "
            "LEFT JOIN sesiones s ON s.usuario_id=u.id AND s.qr=1 "
            "WHERE u.rol='pedidos' AND u.activo=1 ORDER BY u.id"))
    finally:
        con.close()


def renovar_qr(usuario_id):
    """Crea el QR de una cuenta y anula el anterior (sirve si el papel se perdió)."""
    ahora = ahora_cl()
    con = _conn()
    try:
        con.execute('BEGIN IMMEDIATE')
        if not con.execute("SELECT 1 FROM usuarios WHERE id=? AND activo=1 AND rol='pedidos'",
                           (usuario_id,)).fetchone():
            raise ValueError('Solo una cuenta «Pide insumos» activa puede tener QR')
        con.execute('DELETE FROM sesiones WHERE usuario_id=? AND qr=1', (usuario_id,))
        token = secrets.token_urlsafe(16)          # 128 bits; corto para un QR fácil de leer
        con.execute('INSERT INTO sesiones(token,usuario_id,expira,creado,qr) VALUES(?,?,?,?,1)',
                    (token, usuario_id, '9999-12-31', ahora.isoformat(timespec='seconds')))
        con.commit()
        return token
    finally:
        con.close()


def crear_area_qr(nombre):
    """Cuenta de un área (Laboratorio, Clínica…) a la que se entra SOLO con su QR: la
    clave es al azar y nadie la conoce."""
    nombre = _norm(nombre)[:40]
    base = re.sub(r'[^a-z0-9]+', '-', sin_tildes(nombre).lower()).strip('-')
    if len(base) < 2:
        raise ValueError('Escribe el nombre del área')
    try:
        uid = crear_usuario('qr-' + base, nombre, secrets.token_urlsafe(24), rol='pedidos')
    except ValueError as e:
        raise ValueError('Ya existe un QR con ese nombre' if 'Ya existe' in str(e) else str(e))
    renovar_qr(uid)
    return uid


def listar_usuarios():
    con = _conn()
    try:
        return _rows(con.execute(
            'SELECT id,email,nombre,rol,activo,creado,puesto,rol_tareas FROM usuarios ORDER BY nombre'))
    finally:
        con.close()


def actualizar_usuario(usuario_id, nombre=None, rol=None, activo=None, password=None,
                       email=None, puesto=None, rol_tareas=None):
    """Editar un usuario. 'password' sirve de RESTABLECER CLAVE (lo usa el admin cuando
    alguien la olvida): además de cambiarla, cierra las sesiones abiertas de ese usuario.
    'email' es el nombre de usuario para entrar."""
    sets, vals = [], []
    if nombre is not None:
        sets.append('nombre=?'); vals.append(_norm(nombre))
    if email is not None:
        usuario = _norm(email).lower()
        if len(usuario) < 3 or ' ' in usuario:
            raise ValueError('Nombre de usuario inválido (mínimo 3 caracteres, sin espacios)')
        sets.append('email=?'); vals.append(usuario)
    if rol is not None:
        if rol not in ROLES:
            raise ValueError('Rol inválido')
        sets.append('rol=?'); vals.append(rol)
    if activo is not None:
        sets.append('activo=?'); vals.append(1 if activo else 0)
    if puesto is not None:
        sets.append('puesto=?'); vals.append(_validar_puesto(puesto))
    if rol_tareas is not None:
        if rol_tareas not in ROLES_TAREAS:
            raise ValueError('Rol de Tareas inválido')
        sets.append('rol_tareas=?'); vals.append(rol_tareas)
    if password is not None:
        if len(password) < 6:
            raise ValueError('La contraseña debe tener al menos 6 caracteres')
        ph, salt = _hash_password(password)
        sets += ['password_hash=?', 'salt=?']; vals += [ph, salt]
    if not sets:
        return
    vals.append(usuario_id)
    con = _conn()
    try:
        con.execute(f'UPDATE usuarios SET {",".join(sets)} WHERE id=?', vals)
        # Clave cambiada o cuenta desactivada → invalidar sus sesiones abiertas.
        if password is not None or activo is False:
            con.execute('DELETE FROM sesiones WHERE usuario_id=?', (usuario_id,))
        con.commit()
    except sqlite3.IntegrityError:
        raise ValueError('Ya existe un usuario con ese nombre de usuario')
    finally:
        con.close()


# ══════════════════════════════════════════════════════════════════════════════
# CATEGORÍAS
# ══════════════════════════════════════════════════════════════════════════════

def crear_categoria(nombre, ambito='operacion'):
    nombre = _norm(nombre)
    if not nombre:
        raise ValueError('Falta el nombre de la categoría')
    if ambito not in AMBITOS:
        ambito = 'operacion'
    con = _conn()
    try:
        cur = con.execute('INSERT INTO categorias(nombre,ambito,archivada,creado) '
                          'VALUES(?,?,0,?)', (nombre, ambito, _hoy_cl()))
        con.commit()
        return cur.lastrowid
    finally:
        con.close()


def listar_categorias(incluir_archivadas=False, solo_ambito=None):
    """solo_ambito='operacion' devuelve únicamente las categorías operativas (lo que
    puede ver el rol inventario)."""
    con = _conn()
    try:
        q = 'SELECT * FROM categorias'
        cond, vals = [], []
        if not incluir_archivadas:
            cond.append('archivada=0')
        if solo_ambito in AMBITOS:
            cond.append('ambito=?'); vals.append(solo_ambito)
        if cond:
            q += ' WHERE ' + ' AND '.join(cond)
        q += ' ORDER BY ambito, nombre'
        return _rows(con.execute(q, vals))
    finally:
        con.close()


def ids_categorias_ambito(ambito):
    """IDs de las categorías de un ámbito (para filtrar compras)."""
    con = _conn()
    try:
        return [r['id'] for r in con.execute('SELECT id FROM categorias WHERE ambito=?', (ambito,))]
    finally:
        con.close()


def renombrar_categoria(cat_id, nombre=None, ambito=None):
    sets, vals = [], []
    if nombre is not None:
        nombre = _norm(nombre)
        if not nombre:
            raise ValueError('Falta el nombre')
        sets.append('nombre=?'); vals.append(nombre)
    if ambito is not None:
        if ambito not in AMBITOS:
            raise ValueError('Ámbito inválido')
        sets.append('ambito=?'); vals.append(ambito)
    if not sets:
        return
    vals.append(cat_id)
    con = _conn()
    try:
        con.execute(f'UPDATE categorias SET {",".join(sets)} WHERE id=?', vals)
        con.commit()
    finally:
        con.close()


def archivar_categoria(cat_id, archivar=True):
    con = _conn()
    try:
        con.execute('UPDATE categorias SET archivada=? WHERE id=?',
                    (1 if archivar else 0, cat_id))
        con.commit()
    finally:
        con.close()


# ══════════════════════════════════════════════════════════════════════════════
# PROVEEDORES
# ══════════════════════════════════════════════════════════════════════════════

def crear_proveedor(nombre, rut='', contacto='', notas=''):
    nombre = _norm(nombre)
    if not nombre:
        raise ValueError('Falta el nombre del proveedor')
    con = _conn()
    try:
        cur = con.execute(
            'INSERT INTO proveedores(nombre,rut,contacto,notas,archivado,creado) '
            'VALUES(?,?,?,?,0,?)',
            (nombre, _norm(rut), _norm(contacto), _norm(notas), _hoy_cl()))
        con.commit()
        return cur.lastrowid
    finally:
        con.close()


def listar_proveedores(buscar='', incluir_archivados=False, solo_ambito=None):
    """solo_ambito (rol inventario) oculta los proveedores confidenciales: el nombre
    solo ya dice a quién se le paga (Sueldos, PreviRed, un doctor)."""
    con = _conn()
    try:
        q = 'SELECT * FROM proveedores'
        cond, vals = [], []
        if not incluir_archivados:
            cond.append('archivado=0')
        if solo_ambito in AMBITOS:
            cond.append('COALESCE(confidencial,0)=0')
        if _norm(buscar):
            cond.append('(nombre LIKE ? OR rut LIKE ?)')
            like = f'%{_norm(buscar)}%'
            vals += [like, like]
        if cond:
            q += ' WHERE ' + ' AND '.join(cond)
        q += ' ORDER BY nombre'
        return _rows(con.execute(q, vals))
    finally:
        con.close()


def proveedor_confidencial(prov_id):
    if not prov_id:
        return False
    con = _conn()
    try:
        r = con.execute('SELECT confidencial FROM proveedores WHERE id=?', (prov_id,)).fetchone()
        return bool(r and r['confidencial'])
    finally:
        con.close()


def actualizar_proveedor(prov_id, **campos):
    permit = {'nombre', 'rut', 'contacto', 'notas', 'archivado', 'confidencial',
              'email_pedido', 'whatsapp_pedido', 'web_pedido'}
    banderas = {'archivado', 'confidencial'}
    sets, vals = [], []
    for k, v in campos.items():
        if k in permit:
            sets.append(f'{k}=?')
            vals.append((1 if v else 0) if k in banderas else _norm(v))
    if not sets:
        return
    vals.append(prov_id)
    con = _conn()
    try:
        con.execute(f'UPDATE proveedores SET {",".join(sets)} WHERE id=?', vals)
        con.commit()
    finally:
        con.close()


# Todo lo que apunta a un proveedor. Una tabla nueva con `proveedor_id` va acá.
_TABLAS_CON_PROVEEDOR = (('compras', 'compras'), ('recurrentes', 'suscripciones'),
                         ('gastos_fijos', 'gastos_obligatorios'))


def _uso_proveedor(con, prov_id):
    return {k: con.execute(f'SELECT COUNT(*) AS n FROM {t} WHERE proveedor_id=?',
                           (prov_id,)).fetchone()['n']
            for k, t in _TABLAS_CON_PROVEEDOR}


def uso_proveedor(prov_id):
    """Cuántas cosas dependen de este proveedor (se muestra antes de eliminarlo)."""
    con = _conn()
    try:
        return _uso_proveedor(con, prov_id)
    finally:
        con.close()


def eliminar_proveedor(prov_id, destino_id=None, sin_proveedor=False):
    """Borra un proveedor DE VERDAD (anotado mal o repetido). Los pagos nunca se borran:
    si el proveedor tiene algo colgando, hay que decir a dónde va — a otro proveedor
    (`destino_id`) o quedar sin proveedor (`sin_proveedor`). Devuelve lo que se movió.

    Todo en UNA transacción."""
    prov_id = int(prov_id or 0)
    destino_id = int(destino_id) if destino_id else None
    if destino_id == prov_id:
        raise ValueError('Elige un proveedor distinto del que vas a eliminar')
    con = _conn()
    try:
        con.execute('BEGIN IMMEDIATE')
        q = 'SELECT * FROM proveedores WHERE id=?'
        origen = con.execute(q, (prov_id,)).fetchone()
        if not origen:
            raise ValueError('Proveedor no encontrado')
        destino = con.execute(q, (destino_id,)).fetchone() if destino_id else None
        if destino_id and not destino:
            raise ValueError('El proveedor de destino no existe')
        uso = _uso_proveedor(con, prov_id)
        if any(uso.values()):
            if not destino_id and not sin_proveedor:
                raise ValueError('Este proveedor tiene pagos anotados: elige a qué '
                                 'proveedor pasarlos')
            # El gasto fijo reconoce su pago por el proveedor: sin él queda ciego.
            if not destino_id and uso['gastos_fijos']:
                raise ValueError('Tiene gastos fijos del mes: hay que pasarlos a otro '
                                 'proveedor, no pueden quedar sin ninguno')
            # La confidencialidad vive en el proveedor: moverlos a uno normal (o a
            # ninguno) se los mostraría al rol Inventario.
            if origen['confidencial'] and not (destino and destino['confidencial']):
                raise ValueError('Es un proveedor confidencial: sus pagos solo pueden '
                                 'pasar a otro proveedor confidencial (márcalo primero)')
            for _, tabla in _TABLAS_CON_PROVEEDOR:
                con.execute(f'UPDATE {tabla} SET proveedor_id=? WHERE proveedor_id=?',
                            (destino_id, prov_id))
        # Las solicitudes y los enlaces de compra no son pagos: siguen al destino si hay
        # uno; si no, la base los suelta sola (ON DELETE).
        if destino_id:
            con.execute('UPDATE pendientes_compra SET proveedor_id=? WHERE proveedor_id=?',
                        (destino_id, prov_id))
            con.execute('UPDATE OR IGNORE producto_proveedor SET proveedor_id=? WHERE proveedor_id=?',
                        (destino_id, prov_id))
        con.execute('DELETE FROM proveedores WHERE id=?', (prov_id,))
        con.commit()
        return uso
    finally:
        con.close()


# ══════════════════════════════════════════════════════════════════════════════
# PRODUCTOS + CÓDIGOS
# ══════════════════════════════════════════════════════════════════════════════

def crear_producto(nombre, categoria_prod='', unidad='unidad', stock_minimo=0,
                   notas='', stock_inicial=0):
    nombre = _norm(nombre)
    if not nombre:
        raise ValueError('Falta el nombre del producto')
    if unidad not in UNIDADES:
        unidad = 'unidad'
    con = _conn()
    try:
        cur = con.execute(
            'INSERT INTO productos(nombre,categoria_prod,unidad,stock_actual,'
            'stock_minimo,notas,archivado,creado) VALUES(?,?,?,?,?,?,0,?)',
            (nombre, _norm(categoria_prod), unidad, float(stock_inicial or 0),
             float(stock_minimo or 0), _norm(notas), _hoy_cl()))
        prod_id = cur.lastrowid
        if float(stock_inicial or 0) > 0:
            con.execute(
                'INSERT INTO movimientos_stock(producto_id,tipo,cantidad,motivo,creado) '
                'VALUES(?,?,?,?,?)',
                (prod_id, 'entrada', float(stock_inicial), 'Stock inicial',
                 ahora_cl().isoformat(timespec='seconds')))
        con.commit()
        return prod_id
    finally:
        con.close()


def listar_productos(buscar='', incluir_archivados=False):
    con = _conn()
    try:
        q = 'SELECT * FROM productos'
        cond, vals = [], []
        if not incluir_archivados:
            cond.append('archivado=0')
        if _norm(buscar):
            cond.append('(nombre LIKE ? OR categoria_prod LIKE ?)')
            like = f'%{_norm(buscar)}%'
            vals += [like, like]
        if cond:
            q += ' WHERE ' + ' AND '.join(cond)
        q += ' ORDER BY nombre'
        return _rows(con.execute(q, vals))
    finally:
        con.close()


def obtener_producto(prod_id):
    con = _conn()
    try:
        p = _row(con.execute('SELECT * FROM productos WHERE id=?', (prod_id,)).fetchone())
        if p:
            p['codigos'] = _rows(con.execute(
                'SELECT codigo,origen FROM codigos_producto WHERE producto_id=?', (prod_id,)))
        return p
    finally:
        con.close()


def actualizar_producto(prod_id, **campos):
    permit = {'nombre', 'categoria_prod', 'unidad', 'stock_minimo', 'notas', 'archivado'}
    sets, vals = [], []
    for k, v in campos.items():
        if k not in permit:
            continue
        if k == 'nombre':
            v = _norm(v)
            if not v:
                raise ValueError('El nombre no puede quedar vacío')
            sets.append('nombre=?'); vals.append(v)
        elif k == 'stock_minimo':
            sets.append('stock_minimo=?'); vals.append(float(v or 0))
        elif k == 'archivado':
            sets.append('archivado=?'); vals.append(1 if v else 0)
        else:
            sets.append(f'{k}=?'); vals.append(_norm(v))
    if not sets:
        return
    vals.append(prod_id)
    con = _conn()
    try:
        con.execute(f'UPDATE productos SET {",".join(sets)} WHERE id=?', vals)
        con.commit()
    finally:
        con.close()


def eliminar_producto(prod_id):
    """Borra un producto DE VERDAD (no solo archivar). Solo se permite si nunca tuvo
    compras registradas — borrarlo con historial de compras dejaría ítems huérfanos y
    distorsionaría reportes pasados. Si tiene historial, hay que archivarlo en su lugar
    (actualizar_producto con archivado=True) o cancelar cualquier pendiente asociado."""
    con = _conn()
    try:
        n = con.execute('SELECT COUNT(*) AS n FROM compra_items WHERE producto_id=?',
                        (prod_id,)).fetchone()['n']
        if n > 0:
            raise ValueError('Este producto tiene compras registradas — no se puede '
                             'eliminar sin perder ese historial. Archívalo en su lugar.')
        # codigos_producto, movimientos_stock y pendientes_compra tienen ON DELETE
        # CASCADE hacia productos, así que se limpian solos.
        con.execute('DELETE FROM productos WHERE id=?', (prod_id,))
        con.commit()
    finally:
        con.close()


def fusionar_productos(origen_id, destino_id, usuario_id=None, forzar_unidad=False):
    """Junta dos productos que son el mismo: `origen` desaparece y TODO su rastro pasa
    a `destino` — compras (historial de precios), movimientos (el consumo que usan las
    sugerencias de compra), códigos de barras/QR, solicitudes pendientes y etiquetas en
    cola. El stock se SUMA.

    Existe porque el catálogo se armó de dos Excel y de altas a mano: el mismo insumo
    quedó dos veces (idéntico, o escrito distinto), con el stock y el historial
    partidos en dos. Archivar el duplicado no sirve: su historial se pierde de vista.

    Todo en UNA transacción: si algo falla, no queda un producto a medio mover.

    ⚠️ Si las unidades difieren (caja vs unidad) sumar el stock sería un error — 3 cajas
    + 40 unidades no son 43 de nada — así que se rechaza salvo `forzar_unidad=True`."""
    origen_id, destino_id = int(origen_id), int(destino_id)
    if origen_id == destino_id:
        raise ValueError('Elige dos productos distintos')
    con = _conn()
    try:
        o = con.execute('SELECT * FROM productos WHERE id=?', (origen_id,)).fetchone()
        d = con.execute('SELECT * FROM productos WHERE id=?', (destino_id,)).fetchone()
        if not o or not d:
            raise ValueError('Producto no encontrado')
        if o['unidad'] != d['unidad'] and not forzar_unidad:
            raise ValueError(f'Las unidades no coinciden («{o["unidad"]}» y «{d["unidad"]}»): '
                             f'el stock no se puede sumar tal cual. Revisa antes de fusionar.')

        con.execute('UPDATE compra_items SET producto_id=? WHERE producto_id=?',
                    (destino_id, origen_id))
        con.execute('UPDATE movimientos_stock SET producto_id=? WHERE producto_id=?',
                    (destino_id, origen_id))
        con.execute('UPDATE codigos_producto SET producto_id=? WHERE producto_id=?',
                    (destino_id, origen_id))
        con.execute('UPDATE cola_impresion SET producto_id=? WHERE producto_id=?',
                    (destino_id, origen_id))
        con.execute('UPDATE pendientes_compra SET producto_id=? WHERE producto_id=?',
                    (destino_id, origen_id))
        con.execute('UPDATE OR IGNORE producto_proveedor SET producto_id=? WHERE producto_id=?',
                    (destino_id, origen_id))
        # Dos solicitudes pendientes del mismo insumo quedarían duplicadas: se deja la
        # de mayor cantidad y las demás se cancelan (no se borran: son historial).
        pend = con.execute(
            "SELECT id FROM pendientes_compra WHERE producto_id=? AND estado='pendiente' "
            "ORDER BY cantidad_sugerida DESC, id", (destino_id,)).fetchall()
        ahora = ahora_cl().isoformat(timespec='seconds')
        # Si uno de los dos ya venía en camino, ese manda: dejar además el pendiente haría
        # pedirlo dos veces. Lo que pidió cada persona sigue a la fila que queda.
        pedido = con.execute("SELECT id FROM pendientes_compra WHERE producto_id=? AND "
                             "estado='pedido' ORDER BY id", (destino_id,)).fetchone()
        queda = pedido or (pend[0] if pend else None)
        for r in pend if pedido else pend[1:]:
            con.execute('UPDATE pedidos_personas SET pendiente_id=? WHERE pendiente_id=?',
                        (queda['id'], r['id']))
            con.execute("UPDATE pendientes_compra SET estado='cancelado', resuelto=?, "
                        "nota=COALESCE(nota,'') || ' (fusión de productos)' WHERE id=?",
                        (ahora, r['id']))

        stock = round(float(d['stock_actual'] or 0) + float(o['stock_actual'] or 0), 4)
        notas = _norm(d['notas'])
        # El nombre viejo queda en las notas: si alguien lo busca en una factura
        # antigua, sabe a dónde fue a parar.
        alias = f'Fusionado con «{o["nombre"]}» (#{origen_id}) el {ahora[:10]}.'
        notas = (notas + '\n' + alias).strip() if notas else alias
        if _norm(o['notas']):
            notas += ' Notas del otro: ' + _norm(o['notas'])
        con.execute(
            'UPDATE productos SET stock_actual=?, stock_minimo=?, marca=?, categoria_prod=?, '
            'notas=?, archivado=? WHERE id=?',
            (stock, max(float(d['stock_minimo'] or 0), float(o['stock_minimo'] or 0)),
             d['marca'] or o['marca'],
             _norm(d['categoria_prod']) or _norm(o['categoria_prod']),
             notas,
             # Si cualquiera de los dos estaba en uso, el que queda está en uso.
             0 if not (d['archivado'] and o['archivado']) else 1,
             destino_id))
        # Un 'ajuste' guarda el valor FIJADO: deja en el historial cuánto quedó y por qué.
        con.execute(
            'INSERT INTO movimientos_stock(producto_id,tipo,cantidad,motivo,usuario_id,creado) '
            'VALUES(?,?,?,?,?,?)',
            (destino_id, 'ajuste', stock,
             f'Fusión con «{o["nombre"]}»: {_fmt_cant(d["stock_actual"] or 0)} + '
             f'{_fmt_cant(o["stock_actual"] or 0)} = {_fmt_cant(stock)}',
             usuario_id, ahora))
        con.execute('DELETE FROM productos WHERE id=?', (origen_id,))
        con.commit()
        return {'destino_id': destino_id, 'stock': stock}
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def _clave_producto(nombre):
    """Nombre reducido para comparar: sin tildes, minúsculas, sin paréntesis ni
    comillas y con las palabras ORDENADAS (así 'Guantes nitrilo M' y 'Nitrilo guantes
    M' coinciden).

    ⚠️ Los demás símbolos SE CONSERVAN: el catálogo usa la notación de cuadrante de
    Palmer ('Tubo ... 6┘' y 'Tubo ... └6' son el primer molar derecho e izquierdo), y
    borrarlos hacía ver como duplicados a tubos de dientes distintos."""
    t = re.sub(r"""[()"'!?*;:]+""", ' ', sin_tildes(nombre or '').lower())
    palabras = [p.rstrip('.') for p in t.split() if p.rstrip('.')]
    return ' '.join(sorted(palabras))


def _simbolos(clave):
    """Los caracteres que no son letra, número, espacio, punto ni coma: la notación de
    cuadrante y similares. Si difieren, dos nombres no son el mismo producto."""
    return sorted(c for c in clave if not (c.isalnum() or c in ' .,'))


def _es_variante(ka, kb):
    """True si los nombres difieren en una palabra REEMPLAZADA por otra distinta:
    'Inf' por 'Sup', talla 'L' por 'M', 'Mini' por 'Maxi', 'MBT' por 'Roth'. Eso es otro
    producto de la misma familia, no un duplicado — y es la mayoría de los parecidos del
    catálogo. Un error de tipeo ('Hydrogum'/'Hydrogun', 'Plano'/'Planos') o una palabra
    AGREGADA ('Rojo'/'Rojo Claro') sí se propone, para que una persona lo mire."""
    import difflib
    ta, tb = set(ka.split()), set(kb.split())
    solo_a, solo_b = ta - tb, tb - ta
    if not solo_a or not solo_b:
        return False
    for x in solo_a:
        if len(x) < 4 or not any(len(y) >= 4 and
                                 difflib.SequenceMatcher(None, x, y).ratio() >= 0.8
                                 for y in solo_b):
            return True
    return False


def posibles_duplicados(umbral=0.88, limite=200):
    """Pares de productos que probablemente son el mismo, para revisarlos y fusionar.

    - 'igual': el nombre coincide al ignorar mayúsculas, tildes, puntuación y orden de
      las palabras. Casi seguro duplicado.
    - 'parecido': nombres muy similares (difflib ≥ umbral). Requiere mirarlo: 'Fresa
      redonda 1' y 'Fresa redonda 2' se parecen y NO son lo mismo, por eso solo se
      proponen, nunca se fusionan solos.

    Para no comparar todo contra todo (~400.000 pares con 900 productos), solo se
    comparan los que comparten la primera palabra del nombre."""
    import difflib
    prods = listar_productos(incluir_archivados=False)
    info = []
    for p in prods:
        clave = _clave_producto(p['nombre'])
        if clave:
            info.append((p, clave))
    por_primera = {}
    for p, clave in info:
        primera = (re.findall(r'[a-z0-9]+', sin_tildes(p['nombre']).lower()) or [''])[0]
        por_primera.setdefault(primera, []).append((p, clave))

    pares, vistos = [], set()
    for grupo in por_primera.values():
        for i in range(len(grupo)):
            for j in range(i + 1, len(grupo)):
                (a, ka), (b, kb) = grupo[i], grupo[j]
                if _simbolos(ka) != _simbolos(kb):
                    continue
                if ka == kb:
                    tipo, score = 'igual', 1.0
                else:
                    sm = difflib.SequenceMatcher(None, ka, kb)
                    if sm.quick_ratio() < umbral:
                        continue
                    score = sm.ratio()
                    if score < umbral:
                        continue
                    # Los números distinguen tamaños y medidas: '2.0 x 14' ≠ '2.0 x 12'.
                    # Si difieren, no es un duplicado aunque el resto sea igual.
                    if re.findall(r'\d+(?:\.\d+)?', ka) != re.findall(r'\d+(?:\.\d+)?', kb):
                        continue
                    if _es_variante(ka, kb):
                        continue
                    tipo = 'parecido'
                k = (min(a['id'], b['id']), max(a['id'], b['id']))
                if k in vistos:
                    continue
                vistos.add(k)
                pares.append({'tipo': tipo, 'similitud': round(score, 3),
                              'a': _resumen_prod(a), 'b': _resumen_prod(b)})
    pares.sort(key=lambda x: (x['tipo'] != 'igual', -x['similitud'], x['a']['nombre']))
    return pares[:limite]


def _resumen_prod(p):
    return {k: p.get(k) for k in ('id', 'nombre', 'unidad', 'marca', 'categoria_prod',
                                  'stock_actual', 'stock_minimo')}


def producto_por_codigo(codigo):
    """Resuelve un código escaneado (barras/QR de cualquier origen) a su producto."""
    codigo = _norm(codigo)
    if not codigo:
        return None
    con = _conn()
    try:
        r = con.execute(
            'SELECT p.* FROM codigos_producto c JOIN productos p ON p.id=c.producto_id '
            'WHERE c.codigo=?', (codigo,)).fetchone()
        return _row(r)
    finally:
        con.close()


def agregar_codigo(prod_id, codigo, origen='fabricante'):
    """Asocia un código a un producto (mapeo-al-primer-escaneo). Si el código ya
    estaba en OTRO producto, lanza ValueError."""
    codigo = _norm(codigo)
    if not codigo:
        raise ValueError('Código vacío')
    con = _conn()
    try:
        ya = con.execute('SELECT producto_id FROM codigos_producto WHERE codigo=?',
                         (codigo,)).fetchone()
        if ya:
            if ya['producto_id'] == prod_id:
                return False  # ya estaba en este producto
            raise ValueError('Ese código ya está asignado a otro producto')
        con.execute('INSERT INTO codigos_producto(codigo,producto_id,origen,creado) '
                    'VALUES(?,?,?,?)',
                    (codigo, prod_id, origen if origen in ('fabricante', 'propio') else 'fabricante',
                     ahora_cl().isoformat(timespec='seconds')))
        con.commit()
        return True
    finally:
        con.close()


def generar_codigo_propio(prod_id):
    """Crea un código propio único para un producto sin código de fabricante, listo
    para imprimir en etiqueta. Formato: OR-<prod_id>-<aleatorio>."""
    codigo = f"OR-{prod_id}-{secrets.token_hex(3).upper()}"
    agregar_codigo(prod_id, codigo, origen='propio')
    return codigo


def _filtro_visible(solo_ambito):
    """(sql, params) que deja solo las compras que puede ver un rol con `solo_operacion`:
    su categoría es de ese ámbito (o no tiene) y el proveedor no es confidencial. Es el
    mismo criterio de listar_compras; espera los alias `c`, `cat` y `pr`."""
    if solo_ambito not in AMBITOS:
        return '', []
    return (' AND (cat.ambito=? OR c.categoria_id IS NULL) AND COALESCE(pr.confidencial,0)=0',
            [solo_ambito])


def ultima_compra_producto(prod_id, solo_ambito=None):
    """Última vez que se compró: fecha, proveedor, precio unitario y cantidad.
    ⚠️ Con solo_ambito no cuenta compras que ese rol no ve: un producto comprado en
    «Otros» (administración) mostraba su proveedor y su precio en la lista de Stock."""
    filtro, extra = _filtro_visible(solo_ambito)
    con = _conn()
    try:
        r = con.execute(
            'SELECT c.fecha, c.id AS compra_id, pr.nombre AS proveedor, '
            '       i.precio_unitario, i.cantidad, i.marca '
            'FROM compra_items i JOIN compras c ON c.id=i.compra_id '
            'LEFT JOIN proveedores pr ON pr.id=c.proveedor_id '
            'LEFT JOIN categorias cat ON cat.id=c.categoria_id '
            'WHERE i.producto_id=?' + filtro + ' ORDER BY c.fecha DESC, c.id DESC LIMIT 1',
            [prod_id] + extra).fetchone()
        return _row(r)
    finally:
        con.close()


def historial_precios(prod_id, limite=50, solo_ambito=None):
    """Evolución del precio de un producto: cada compra con fecha, proveedor y precio.
    ⚠️ Con solo_ambito oculta las compras que ese rol no ve (ver ultima_compra_producto)."""
    filtro, extra = _filtro_visible(solo_ambito)
    con = _conn()
    try:
        return _rows(con.execute(
            'SELECT c.fecha, pr.nombre AS proveedor, i.precio_unitario, i.cantidad, i.marca, '
            'i.paquetes, i.por_paquete '
            'FROM compra_items i JOIN compras c ON c.id=i.compra_id '
            'LEFT JOIN proveedores pr ON pr.id=c.proveedor_id '
            'LEFT JOIN categorias cat ON cat.id=c.categoria_id '
            'WHERE i.producto_id=?' + filtro + ' ORDER BY c.fecha DESC, c.id DESC LIMIT ?',
            [prod_id] + extra + [limite]))
    finally:
        con.close()


# ══════════════════════════════════════════════════════════════════════════════
# COMPRAS (cabecera + ítems, transaccional; suma stock)
# ══════════════════════════════════════════════════════════════════════════════

def _moneda_de(cab):
    """Normaliza moneda/tipo de cambio de una cabecera.
    Devuelve (moneda, tipo_cambio). USD → tipo_cambio = CLP por 1 USD (obligatorio);
    CLP → tipo_cambio = 1 siempre."""
    moneda = cab.get('moneda') if cab.get('moneda') in ('CLP', 'USD') else 'CLP'
    if moneda == 'CLP':
        return 'CLP', 1.0
    tc = float(cab.get('tipo_cambio') or 0)
    if tc <= 0:
        raise ValueError('Falta el tipo de cambio (CLP por dólar) para una compra en USD')
    return 'USD', tc


def _total_clp(total_moneda, tipo_cambio, costo_importacion):
    """Total en CLP = (total en su moneda × tipo de cambio) + costo de importación
    (que SIEMPRE viene en CLP, es la boleta del courier/aduana)."""
    return round(float(total_moneda) * float(tipo_cambio) + float(costo_importacion or 0), 2)


CUOTAS_MAX = 48


def _cuotas_de(cab):
    """(cuotas, cuota_inicio) validados desde la cabecera. Sin cuotas o con 1 → (1, None):
    un pago único cuenta en el mes de su fecha, como siempre."""
    crudo = cab.get('cuotas')
    try:
        n = 1 if crudo in (None, '') else int(crudo)
    except (TypeError, ValueError):
        raise ValueError('Cantidad de cuotas no válida')
    if n < 1 or n > CUOTAS_MAX:
        raise ValueError(f'Las cuotas van de 1 a {CUOTAS_MAX}')
    if n == 1:
        return 1, None
    inicio = _periodo(cab.get('cuota_inicio') or '') or _periodo(_norm(cab.get('fecha')) or _hoy_cl())
    if not inicio:
        raise ValueError('Mes de la primera cuota no válido (AAAA-MM)')
    return n, inicio


def _meses_cuotas(cuotas, inicio):
    """['AAAA-MM', …] de cada cuota."""
    return [_sumar_mes(inicio, k) for k in range(cuotas)]


# Fuente de los TOTALES DE GASTO con las cuotas repartidas: una fila por cuota, con la
# misma forma que la tabla `compras` (alias `c`). Una compra en 3 cuotas aparece 3 veces,
# en el día 1 de cada mes y con un tercio del monto; un pago único aparece igual que
# siempre. La usan resumen_gastos y gasto_por_mes_ambito (Reportes, KPIs, reporte
# semanal): así el gasto se ve en los meses en que de verdad se paga.
_SQL_CUOTAS = f"""WITH RECURSIVE _k(k) AS (SELECT 0 UNION ALL SELECT k+1 FROM _k WHERE k < {CUOTAS_MAX - 1}),
_gc AS (
  SELECT c.id, c.categoria_id, c.proveedor_id, c.tipo_gasto, c.naturaleza,
    CASE WHEN COALESCE(c.cuotas,1) > 1
         THEN date(COALESCE(c.cuota_inicio, substr(c.fecha,1,7)) || '-01', '+' || _k.k || ' months')
         ELSE c.fecha END AS fecha,
    (CASE WHEN c.total_clp>0 THEN c.total_clp ELSE c.total END) * 1.0
        / MAX(COALESCE(c.cuotas,1),1) AS total_clp,
    (CASE WHEN c.total_clp>0 THEN c.total_clp ELSE c.total END) * 1.0
        / MAX(COALESCE(c.cuotas,1),1) AS total
  FROM compras c JOIN _k ON _k.k < MAX(COALESCE(c.cuotas,1),1))
"""


def _normalizar_items(items):
    """[(producto_id, marca, cantidad, precio, subtotal, paquetes, por_paquete)] y la suma.
    Valida cada ítem. Un ítem por paquetes ({paquetes, por_paquete, precio_paquete}) se
    guarda en UNIDADES: 2 paquetes de 30 a $15.000 = 60 unidades a $500, subtotal $30.000."""
    norm, subtotal = [], 0.0
    for it in items:
        pid = it.get('producto_id')
        paq = float(it.get('paquetes') or 0)
        por = float(it.get('por_paquete') or 0)
        if paq > 0 or por > 0:
            if paq <= 0 or por <= 0:
                raise ValueError('Indica cuántos paquetes y cuántas unidades trae cada uno')
            precio_paq = float(it.get('precio_paquete') or 0)
            if precio_paq < 0:
                raise ValueError('El precio no puede ser negativo')
            cant, precio, sub = paq * por, precio_paq / por, round(paq * precio_paq, 2)
        else:
            paq = por = None
            cant = float(it.get('cantidad') or 0)
            precio = float(it.get('precio_unitario') or 0)
            if precio < 0:
                raise ValueError('El precio no puede ser negativo')
            sub = round(cant * precio, 2)
        if not pid or cant <= 0:
            raise ValueError('Cada ítem necesita producto y cantidad > 0')
        subtotal += sub
        norm.append((int(pid), _norm(it.get('marca')), cant, precio, sub, paq, por))
    return norm, round(subtotal, 2)


def _insertar_item(con, compra_id, n):
    """Inserta un ítem normalizado y recuerda la última marca y tamaño de paquete."""
    pid, marca, cant, precio, sub, paq, por = n
    con.execute(
        'INSERT INTO compra_items(compra_id,producto_id,marca,cantidad,precio_unitario,'
        'subtotal,paquetes,por_paquete) VALUES(?,?,?,?,?,?,?,?)',
        (compra_id, pid, marca, cant, precio, sub, paq, por))
    # referencial, para prellenar la próxima compra
    if marca:
        con.execute('UPDATE productos SET marca=? WHERE id=?', (marca, pid))
    if por:
        con.execute('UPDATE productos SET por_paquete=? WHERE id=?', (por, pid))


def _insertar_items(con, compra_id, norm_items, usuario_id, ahora):
    """Ítems + entrada de stock + última marca + solicitudes resueltas, dentro de la
    transacción del que llama. Lo comparten crear_compra y detallar_compra."""
    for n in norm_items:
        pid, cant = n[0], n[2]
        _insertar_item(con, compra_id, n)
        con.execute(
            'INSERT INTO movimientos_stock(producto_id,tipo,cantidad,motivo,compra_id,'
            'usuario_id,creado) VALUES(?,?,?,?,?,?,?)',
            (pid, 'entrada', cant, f'Compra #{compra_id}', compra_id, usuario_id, ahora))
        con.execute('UPDATE productos SET stock_actual=stock_actual+? WHERE id=?',
                    (cant, pid))
    # Auto-resolver: si algún producto comprado estaba pendiente por comprar, se
    # marca 'comprado' y sale de la lista de pendientes.
    _resolver_pendientes(con, [n[0] for n in norm_items], compra_id, ahora)


def _validar_detalle_pendiente(con, cab):
    """Una factura que espera sus productos la detalla el rol Inventario. Si es de una
    categoría de administración o de un proveedor confidencial, ese rol NO la ve: quedaría
    pendiente para siempre sin que nadie pueda abrirla."""
    cat = cab.get('categoria_id')
    if cat:
        r = con.execute('SELECT ambito FROM categorias WHERE id=?', (cat,)).fetchone()
        if r and r['ambito'] == 'administracion':
            raise ValueError('Esta categoría es de administración: quien lleva el inventario '
                             'no la ve, así que no podría ingresar sus productos.')
    prov = cab.get('proveedor_id')
    if prov:
        r = con.execute('SELECT confidencial FROM proveedores WHERE id=?', (prov,)).fetchone()
        if r and r['confidencial']:
            raise ValueError('Este proveedor es confidencial: quien lleva el inventario no lo '
                             've, así que no podría ingresar los productos de esta factura.')


def crear_compra(cab, items, usuario_id=None, suscripcion_id=None):
    """Registra una compra completa en UNA transacción.
    cab: dict con fecha, proveedor_id, tipo_doc, nro_doc, forma_pago, tipo_gasto,
         categoria_id, foto_path, notas, moneda, tipo_cambio, costo_despacho,
         costo_importacion, total (opcional; se recalcula de los ítems),
         detalle_pendiente / detalle_nota (factura cuyos productos ingresa otra persona).
    items: lista de dicts {producto_id, marca, cantidad, precio_unitario}.
    suscripcion_id: si esta compra nace de un cargo recurrente (suscripciones), enlaza
    de vuelta para mostrar "generado automáticamente de X" en el detalle.
    Cada ítem suma stock del producto (movimiento 'entrada')."""
    fecha = _norm(cab.get('fecha')) or _hoy_cl()
    tipo_gasto = cab.get('tipo_gasto') if cab.get('tipo_gasto') in TIPOS_GASTO else 'variable'
    items = items or []
    moneda, tc = _moneda_de(cab)
    despacho = round(float(cab.get('costo_despacho') or 0), 2)
    importacion = round(float(cab.get('costo_importacion') or 0), 2)
    pendiente = bool(cab.get('detalle_pendiente')) and not items
    cuotas, cuota_inicio = _cuotas_de(cab)

    # Gasto SIN productos (arriendo, luz, servicios): se registra solo el monto,
    # no toca stock. Requiere un total > 0 en la cabecera. Es también la factura que
    # espera que otra persona ingrese sus productos (detalle_pendiente).
    if not items:
        base = round(float(cab.get('total') or 0), 2)
        if base <= 0:
            raise ValueError('La compra no tiene productos ni monto')
        total = round(base + despacho, 2)
        total_clp = _total_clp(total, tc, importacion)
        ahora = ahora_cl().isoformat(timespec='seconds')
        con = _conn()
        try:
            if pendiente:
                _validar_detalle_pendiente(con, cab)
            cur = con.execute(
                'INSERT INTO compras(fecha,proveedor_id,tipo_doc,nro_doc,forma_pago,'
                'tipo_gasto,categoria_id,moneda,tipo_cambio,costo_despacho,costo_importacion,'
                'total,total_clp,foto_path,notas,suscripcion_id,usuario_id,creado,'
                'detalle_estado,detalle_nota) '
                'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (fecha, cab.get('proveedor_id'), cab.get('tipo_doc'), _norm(cab.get('nro_doc')),
                 cab.get('forma_pago'), tipo_gasto, cab.get('categoria_id'), moneda, tc,
                 despacho, importacion, total, total_clp,
                 cab.get('foto_path'), _norm(cab.get('notas')), suscripcion_id, usuario_id, ahora,
                 'pendiente' if pendiente else None,
                 _norm(cab.get('detalle_nota')) if pendiente else None))
            con.execute('UPDATE compras SET cuotas=?, cuota_inicio=? WHERE id=?',
                        (cuotas, cuota_inicio, cur.lastrowid))
            con.commit()
            return cur.lastrowid
        finally:
            con.close()

    # Calcular subtotales y total desde los ítems (fuente de verdad).
    norm_items, subtotal = _normalizar_items(items)
    total = round(subtotal + despacho, 2)          # ítems + despacho, en la moneda
    total_clp = _total_clp(total, tc, importacion)

    ahora = ahora_cl().isoformat(timespec='seconds')
    con = _conn()
    try:
        cur = con.execute(
            'INSERT INTO compras(fecha,proveedor_id,tipo_doc,nro_doc,forma_pago,'
            'tipo_gasto,categoria_id,moneda,tipo_cambio,costo_despacho,costo_importacion,'
            'total,total_clp,foto_path,notas,suscripcion_id,usuario_id,creado) '
            'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (fecha, cab.get('proveedor_id'), cab.get('tipo_doc'), _norm(cab.get('nro_doc')),
             cab.get('forma_pago'), tipo_gasto, cab.get('categoria_id'), moneda, tc,
             despacho, importacion, total, total_clp,
             cab.get('foto_path'), _norm(cab.get('notas')), suscripcion_id, usuario_id, ahora))
        compra_id = cur.lastrowid
        con.execute('UPDATE compras SET cuotas=?, cuota_inicio=? WHERE id=?',
                    (cuotas, cuota_inicio, compra_id))
        _insertar_items(con, compra_id, norm_items, usuario_id, ahora)
        con.commit()
        return compra_id
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def detallar_compra(compra_id, items, usuario_id=None):
    """Ingresa los productos de una factura que otra persona registró sin ellos
    (detalle_estado='pendiente'). Suma stock y alimenta el historial de precios.

    ⚠️ NO toca el total: el que manda es el de la factura, que es el que aparece en la
    cartola. Si los productos no suman exacto (IVA, descuentos, redondeo) la pantalla lo
    avisa, pero no se recalcula nada.

    ⚠️ Solo una vez: si la compra ya tiene ítems se rechaza, aunque dos personas aprieten
    "Guardar" a la vez — sumar el stock dos veces descuadra el inventario sin que nadie
    lo note. La comprobación y la escritura van en la misma transacción (BEGIN IMMEDIATE)."""
    norm_items, subtotal = _normalizar_items(items or [])
    if not norm_items:
        raise ValueError('Agrega al menos un producto')
    ahora = ahora_cl().isoformat(timespec='seconds')
    con = _conn()
    try:
        con.execute('BEGIN IMMEDIATE')
        c = con.execute('SELECT detalle_estado FROM compras WHERE id=?', (compra_id,)).fetchone()
        if not c:
            raise ValueError('Compra no encontrada')
        if c['detalle_estado'] != 'pendiente':
            raise ValueError('Esta factura no está esperando sus productos'
                             + (' (ya se ingresaron)' if c['detalle_estado'] == 'completo' else ''))
        if con.execute('SELECT COUNT(*) n FROM compra_items WHERE compra_id=?',
                       (compra_id,)).fetchone()['n']:
            raise ValueError('Esta factura ya tiene productos ingresados')
        _insertar_items(con, compra_id, norm_items, usuario_id, ahora)
        con.execute("UPDATE compras SET detalle_estado='completo', detallado_por=?, "
                    "detallado_en=? WHERE id=?", (usuario_id, ahora, compra_id))
        con.commit()
        return {'items': len(norm_items), 'suma_productos': subtotal}
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def contar_por_detallar(solo_ambito=None):
    """Facturas esperando sus productos, con el MISMO filtro que ve quien las abre: el
    contador no puede mostrar una factura que esa persona no puede abrir."""
    return len(listar_compras(detalle='pendiente', solo_ambito=solo_ambito, limite=5000))


# ══════════════════════════════════════════════════════════════════════════════
# CARGOS RECURRENTES (suscripciones): se cargan solos mes a mes hasta que se cortan
# ══════════════════════════════════════════════════════════════════════════════

def _dia_ajustado(anio, mes, dia):
    """Si el día pedido no existe en ese mes (31 en abril, etc.), usa el último día
    real del mes. Así una suscripción del día 31 cobra el 30 en los meses cortos."""
    import calendar
    return min(int(dia), calendar.monthrange(anio, mes)[1])


def _marcar_generada(sub_id, mes_iso):
    con = _conn()
    try:
        con.execute('UPDATE suscripciones SET ultima_generada=? WHERE id=?', (mes_iso, sub_id))
        con.commit()
    finally:
        con.close()


def _proxima_cobranza(sub, hoy):
    """Próxima fecha en que se generará el cargo (o None si ya no corresponde por
    fecha_fin). No mira si YA se generó este mes; el llamador decide qué mostrar."""
    dia_obj = _dia_ajustado(hoy.year, hoy.month, sub['dia_mes'])
    mes_actual = hoy.strftime('%Y-%m')
    if sub.get('ultima_generada') == mes_actual or hoy.day >= dia_obj:
        anio, mes = (hoy.year + 1, 1) if hoy.month == 12 else (hoy.year, hoy.month + 1)
        cand = date(anio, mes, _dia_ajustado(anio, mes, sub['dia_mes']))
    else:
        cand = date(hoy.year, hoy.month, dia_obj)
    if sub.get('fecha_fin') and cand.isoformat() > sub['fecha_fin']:
        return None
    return cand.isoformat()


def crear_suscripcion(datos, usuario_id=None):
    """Crea un cargo recurrente. Si hoy ya alcanzó (o pasó) el día de cobro del mes
    actual, genera de una vez la compra de ESTE mes (para no esperar al barrido de
    mañana); si no, el barrido diario la generará cuando llegue el día.
    datos: nombre, proveedor_id, categoria_id, monto, moneda, tipo_cambio, forma_pago,
           dia_mes (1-31), fecha_inicio, fecha_fin (None/'' = indefinido), notas.
    Devuelve (suscripcion_id, compra_id_generada_o_None)."""
    nombre = _norm(datos.get('nombre'))
    if not nombre:
        raise ValueError('Falta el nombre del cargo recurrente')
    dia_mes = int(datos.get('dia_mes') or 0)
    if not (1 <= dia_mes <= 31):
        raise ValueError('El día del mes debe estar entre 1 y 31')
    monto = round(float(datos.get('monto') or 0), 2)
    if monto <= 0:
        raise ValueError('Falta el monto del cargo')
    moneda, tc = _moneda_de(datos)
    fecha_inicio = _norm(datos.get('fecha_inicio')) or _hoy_cl()
    fecha_fin = _norm(datos.get('fecha_fin')) or None
    if fecha_fin and fecha_fin < fecha_inicio:
        raise ValueError('La fecha de término no puede ser anterior al inicio')
    ahora = ahora_cl().isoformat(timespec='seconds')
    con = _conn()
    try:
        cur = con.execute(
            'INSERT INTO suscripciones(nombre,proveedor_id,categoria_id,monto,moneda,'
            'tipo_cambio,forma_pago,dia_mes,fecha_inicio,fecha_fin,activa,notas,'
            'ultima_generada,usuario_id,creado) VALUES(?,?,?,?,?,?,?,?,?,?,1,?,NULL,?,?)',
            (nombre, datos.get('proveedor_id'), datos.get('categoria_id'), monto, moneda, tc,
             datos.get('forma_pago'), dia_mes, fecha_inicio, fecha_fin,
             _norm(datos.get('notas')), usuario_id, ahora))
        sub_id = cur.lastrowid
        con.commit()
    finally:
        con.close()

    compra_id = None
    hoy = ahora_cl().date()
    dia_obj = _dia_ajustado(hoy.year, hoy.month, dia_mes)
    ya_llego = (hoy.day >= dia_obj and hoy.isoformat() >= fecha_inicio
                and (not fecha_fin or hoy.isoformat() <= fecha_fin))
    if ya_llego:
        compra_id = crear_compra({
            'fecha': hoy.isoformat(), 'proveedor_id': datos.get('proveedor_id'),
            'tipo_doc': 'otro', 'forma_pago': datos.get('forma_pago'),
            'tipo_gasto': 'recurrente', 'categoria_id': datos.get('categoria_id'),
            'moneda': moneda, 'tipo_cambio': tc, 'foto_path': datos.get('foto_path'),
            'notas': f'{nombre} (cargo recurrente)', 'total': monto,
        }, [], usuario_id, suscripcion_id=sub_id)
        _marcar_generada(sub_id, hoy.strftime('%Y-%m'))
    return sub_id, compra_id


def listar_suscripciones(solo_activas=False, solo_ambito=None):
    """solo_ambito (rol inventario): mismo criterio que listar_compras — ni cargos
    administrativos ni de proveedores confidenciales."""
    con = _conn()
    try:
        q = ('SELECT s.*, pr.nombre AS proveedor_nombre, cat.nombre AS categoria_nombre '
             'FROM suscripciones s LEFT JOIN proveedores pr ON pr.id=s.proveedor_id '
             'LEFT JOIN categorias cat ON cat.id=s.categoria_id')
        cond, vals = [], []
        if solo_activas:
            cond.append('s.activa=1')
        if solo_ambito in AMBITOS:
            cond.append('(cat.ambito=? OR s.categoria_id IS NULL)'); vals.append(solo_ambito)
            cond.append('COALESCE(pr.confidencial,0)=0')
        if cond:
            q += ' WHERE ' + ' AND '.join(cond)
        q += ' ORDER BY s.activa DESC, s.nombre'
        rows = _rows(con.execute(q, vals))
    finally:
        con.close()
    hoy = ahora_cl().date()
    for r in rows:
        r['proxima_cobranza'] = _proxima_cobranza(r, hoy) if r['activa'] else None
    return rows


def actualizar_suscripcion(sub_id, campos):
    """Edita una suscripción activa (monto, día de cobro, proveedor, categoría, forma
    de pago, notas, o acortar la fecha_fin). NO reabre una ya cortada — usar
    crear_suscripcion de nuevo para eso (evita reactivar algo que se cortó a propósito)."""
    permit = {'nombre', 'proveedor_id', 'categoria_id', 'monto', 'forma_pago', 'dia_mes',
              'fecha_fin', 'notas'}
    campos = {k: v for k, v in (campos or {}).items() if k in permit}
    if 'dia_mes' in campos:
        campos['dia_mes'] = int(campos['dia_mes'])
        if not (1 <= campos['dia_mes'] <= 31):
            raise ValueError('El día del mes debe estar entre 1 y 31')
    if 'monto' in campos:
        campos['monto'] = round(float(campos['monto']), 2)
        if campos['monto'] <= 0:
            raise ValueError('Monto inválido')
    if 'nombre' in campos:
        campos['nombre'] = _norm(campos['nombre'])
    if not campos:
        return
    con = _conn()
    try:
        actual = con.execute('SELECT activa FROM suscripciones WHERE id=?', (sub_id,)).fetchone()
        if not actual:
            raise ValueError('Cargo recurrente no encontrado')
        if not actual['activa']:
            raise ValueError('Este cargo ya está cortado; no se puede editar')
        sets = ','.join(f'{k}=?' for k in campos)
        con.execute(f'UPDATE suscripciones SET {sets} WHERE id=?', [*campos.values(), sub_id])
        con.commit()
    finally:
        con.close()


def cortar_suscripcion(sub_id, fecha_fin=None):
    """Corta la recurrencia: desde ahora el barrido diario ya no la genera más. El
    historial de compras ya generadas por este cargo se conserva intacto."""
    fin = _norm(fecha_fin) or _hoy_cl()
    con = _conn()
    try:
        con.execute('UPDATE suscripciones SET activa=0, fecha_fin=? WHERE id=?', (fin, sub_id))
        con.commit()
    finally:
        con.close()


def generar_recurrentes_pendientes(usuario_id=None):
    """Barrido diario: para cada suscripción activa que ya llegó a su día de cobro
    (ajustado a meses cortos) y no se ha generado este mes, crea la compra del mes.
    Si una suscripción ya pasó su fecha_fin, se auto-desactiva sin generar más.
    Devuelve la lista de lo generado (para logging)."""
    hoy = ahora_cl().date()
    mes_actual = hoy.strftime('%Y-%m')
    con = _conn()
    try:
        subs = _rows(con.execute('SELECT * FROM suscripciones WHERE activa=1'))
    finally:
        con.close()
    generadas = []
    for s in subs:
        if s.get('ultima_generada') == mes_actual:
            continue
        if s.get('fecha_fin') and hoy.isoformat() > s['fecha_fin']:
            con2 = _conn()
            try:
                con2.execute('UPDATE suscripciones SET activa=0 WHERE id=?', (s['id'],))
                con2.commit()
            finally:
                con2.close()
            continue
        if s.get('fecha_inicio') and hoy.isoformat() < s['fecha_inicio']:
            continue
        dia_obj = _dia_ajustado(hoy.year, hoy.month, s['dia_mes'])
        if hoy.day < dia_obj:
            continue
        compra_id = crear_compra({
            'fecha': hoy.isoformat(), 'proveedor_id': s['proveedor_id'], 'tipo_doc': 'otro',
            'forma_pago': s['forma_pago'], 'tipo_gasto': 'recurrente',
            'categoria_id': s['categoria_id'], 'moneda': s['moneda'], 'tipo_cambio': s['tipo_cambio'],
            'notas': f"{s['nombre']} (cargo recurrente automático)", 'total': s['monto'],
        }, [], usuario_id or s.get('usuario_id'), suscripcion_id=s['id'])
        _marcar_generada(s['id'], mes_actual)
        generadas.append({'suscripcion_id': s['id'], 'nombre': s['nombre'], 'compra_id': compra_id,
                          'monto': s['monto'], 'moneda': s['moneda']})
    return generadas


def actualizar_compra(compra_id, campos):
    """Edita la cabecera de una compra ya registrada (NO los ítems). El uso clave es
    agregar el COSTO DE IMPORTACIÓN que llega después (FedEx/DHL/aduana), o corregir
    despacho, tipo de cambio, moneda, proveedor, categoría, etc. Recalcula total y
    total_clp a partir de los ítems existentes + los costos nuevos."""
    permit = {'fecha', 'proveedor_id', 'tipo_doc', 'nro_doc', 'forma_pago', 'tipo_gasto',
              'categoria_id', 'notas', 'moneda', 'tipo_cambio', 'costo_despacho',
              'costo_importacion', 'periodo'}
    # El MES QUE CUBRE un pago de gasto fijo (2026-10-20): un pago de septiembre anotado
    # con la pestaña parada en octubre quedaba contando para octubre, y no había cómo
    # corregirlo sin borrarlo. '' lo deja sin mes (cuenta por su fecha).
    if 'periodo' in (campos or {}):
        crudo = _norm(campos.get('periodo'))
        if crudo and not _periodo(crudo):
            raise ValueError('Mes no válido (AAAA-MM)')
    con = _conn()
    try:
        actual = _row(con.execute('SELECT * FROM compras WHERE id=?', (compra_id,)).fetchone())
        if not actual:
            raise ValueError('Compra no encontrada')
        nuevo = {**actual, **{k: v for k, v in (campos or {}).items() if k in permit}}
        # Una factura que espera sus productos no puede pasar a algo que Inventario no ve:
        # quedaría pendiente para siempre sin que nadie la pueda abrir.
        if nuevo.get('detalle_estado') == 'pendiente':
            _validar_detalle_pendiente(con, nuevo)
        if nuevo.get('tipo_gasto') not in TIPOS_GASTO:
            nuevo['tipo_gasto'] = 'variable'
        moneda, tc = _moneda_de(nuevo)
        despacho = round(float(nuevo.get('costo_despacho') or 0), 2)
        importacion = round(float(nuevo.get('costo_importacion') or 0), 2)
        # base = suma de ítems (en la moneda). Si no hay ítems (gasto directo), se
        # conserva el 'base' implícito del total anterior menos su despacho anterior.
        fila = con.execute('SELECT COALESCE(SUM(subtotal),0) AS s, COUNT(*) AS n '
                           'FROM compra_items WHERE compra_id=?', (compra_id,)).fetchone()
        # En una factura de dos manos el total es el de la factura, no la suma de los
        # productos (que suele ir sin IVA): editar la forma de pago no puede pisarlo.
        if fila['n'] > 0 and not actual.get('detalle_estado'):
            base = round(fila['s'], 2)
        else:
            base = round(float(actual['total']) - float(actual['costo_despacho'] or 0), 2)
        total = round(base + despacho, 2)
        total_clp = _total_clp(total, tc, importacion)
        con.execute(
            'UPDATE compras SET fecha=?,proveedor_id=?,tipo_doc=?,nro_doc=?,forma_pago=?,'
            'tipo_gasto=?,categoria_id=?,moneda=?,tipo_cambio=?,costo_despacho=?,'
            'costo_importacion=?,total=?,total_clp=?,notas=? WHERE id=?',
            (_norm(nuevo.get('fecha')) or actual['fecha'], nuevo.get('proveedor_id'),
             nuevo.get('tipo_doc'), _norm(nuevo.get('nro_doc')), nuevo.get('forma_pago'),
             nuevo['tipo_gasto'], nuevo.get('categoria_id'), moneda, tc, despacho,
             importacion, total, total_clp, _norm(nuevo.get('notas')), compra_id))
        if 'periodo' in (campos or {}):
            con.execute('UPDATE compras SET periodo=? WHERE id=?',
                        (_periodo(campos.get('periodo')) or None, compra_id))
        con.commit()
        return {'total': total, 'total_clp': total_clp, 'moneda': moneda}
    finally:
        con.close()


def listar_compras(desde=None, hasta=None, proveedor_id=None, categoria_id=None,
                   tipo_gasto=None, limite=200, solo_ambito=None, forma_pago=None,
                   detalle=None):
    """solo_ambito='operacion' oculta las compras de categorías administrativas
    (sueldos, honorarios, impuestos, seguros) — lo usa el rol 'inventario'."""
    con = _conn()
    try:
        q = ('SELECT c.*, pr.nombre AS proveedor_nombre, cat.nombre AS categoria_nombre, '
             'ur.nombre AS registrado_por_nombre '
             'FROM compras c LEFT JOIN proveedores pr ON pr.id=c.proveedor_id '
             'LEFT JOIN usuarios ur ON ur.id=c.usuario_id '
             'LEFT JOIN categorias cat ON cat.id=c.categoria_id')
        cond, vals = [], []
        # Una compra en cuotas entra al período si alguna de sus cuotas cae en él (la
        # cuota k cuenta el día 1 de su mes, igual que en _SQL_CUOTAS). El cruce exacto
        # se termina abajo, en Python, junto con el monto de las cuotas del período.
        if desde or hasta:
            ini = "COALESCE(c.cuota_inicio, substr(c.fecha,1,7)) || '-01'"
            cond.append(
                f"(CASE WHEN COALESCE(c.cuotas,1) > 1 THEN ({ini} <= ? AND "
                f"date({ini}, '+' || (c.cuotas - 1) || ' months') >= ?) "
                "ELSE (c.fecha >= ? AND c.fecha <= ?) END)")
            vals += [hasta or '9999-12-31', desde or '0000-01-01',
                     desde or '0000-01-01', hasta or '9999-12-31']
        if proveedor_id:
            cond.append('c.proveedor_id=?'); vals.append(proveedor_id)
        if categoria_id:
            cond.append('c.categoria_id=?'); vals.append(categoria_id)
        if tipo_gasto in TIPOS_GASTO:
            cond.append('c.tipo_gasto=?'); vals.append(tipo_gasto)
        # 'tarjetas' = cualquier tarjeta de crédito, incluidas las compras antiguas que
        # solo dicen 'credito'.
        if detalle in ('pendiente', 'completo'):
            cond.append('c.detalle_estado=?'); vals.append(detalle)
        if forma_pago == 'tarjetas':
            cond.append("(substr(c.forma_pago,1,3)='tc_' OR c.forma_pago='credito')")
        elif forma_pago:
            cond.append('c.forma_pago=?'); vals.append(forma_pago)
        if solo_ambito in AMBITOS:
            # Sin categoría asignada = se considera operativo. Lo que protege de verdad
            # un pago sensible anotado sin categoría es la marca del PROVEEDOR.
            cond.append('(cat.ambito=? OR c.categoria_id IS NULL)'); vals.append(solo_ambito)
            cond.append('COALESCE(pr.confidencial,0)=0')
        if cond:
            q += ' WHERE ' + ' AND '.join(cond)
        q += ' ORDER BY c.fecha DESC, c.id DESC LIMIT ?'
        vals.append(limite)
        return _con_cuotas_periodo(_rows(con.execute(q, vals)), desde, hasta)
    finally:
        con.close()


def _con_cuotas_periodo(filas, desde=None, hasta=None):
    """Anota en cada compra `monto_periodo` (CLP que cae en el período) y, si es en
    cuotas, `cuotas_periodo` (los números de cuota del período, desde 1). Sin período,
    el monto es el total. Descarta las compras en cuotas sin ninguna cuota en el rango."""
    d, h = desde or '0000-01-01', hasta or '9999-12-31'
    out = []
    for c in filas:
        monto = float(c.get('total_clp') or 0) or float(c.get('total') or 0)
        n = int(c.get('cuotas') or 1)
        if n <= 1:
            c['monto_periodo'] = monto
            out.append(c)
            continue
        inicio = c.get('cuota_inicio') or (c.get('fecha') or '')[:7]
        ks = [k + 1 for k, m in enumerate(_meses_cuotas(n, inicio)) if d <= m + '-01' <= h]
        if not ks:
            continue
        c['cuotas_periodo'] = ks
        c['monto_periodo'] = round(monto * len(ks) / n, 2)
        out.append(c)
    return out


def obtener_compra(compra_id, solo_ambito=None):
    """Devuelve None si la compra está fuera del ámbito permitido (evita que el rol
    inventario vea un sueldo entrando por la URL del detalle)."""
    con = _conn()
    try:
        c = _row(con.execute(
            'SELECT c.*, pr.nombre AS proveedor_nombre, cat.nombre AS categoria_nombre, '
            'cat.ambito AS categoria_ambito, COALESCE(pr.confidencial,0) AS proveedor_confidencial, '
            'ur.nombre AS registrado_por_nombre, ud.nombre AS detallado_por_nombre '
            'FROM compras c LEFT JOIN proveedores pr ON pr.id=c.proveedor_id '
            'LEFT JOIN usuarios ur ON ur.id=c.usuario_id '
            'LEFT JOIN usuarios ud ON ud.id=c.detallado_por '
            'LEFT JOIN categorias cat ON cat.id=c.categoria_id WHERE c.id=?',
            (compra_id,)).fetchone())
        if not c:
            return None
        if solo_ambito in AMBITOS and (c.get('categoria_ambito') not in (None, solo_ambito)
                                       or c.get('proveedor_confidencial')):
            return None
        c['items'] = _rows(con.execute(
            'SELECT i.*, p.nombre AS producto_nombre, p.unidad '
            'FROM compra_items i LEFT JOIN productos p ON p.id=i.producto_id '
            'WHERE i.compra_id=?', (compra_id,)))
        return c
    finally:
        con.close()


def _stock_aplicado(con, compra_id):
    """{producto_id: cantidad} que esta compra tiene sumada hoy en el stock: sus entradas
    menos las salidas que dejaron sus ediciones. Vacío si nunca sumó (histórico)."""
    out = {}
    for r in con.execute(
            "SELECT producto_id, tipo, cantidad FROM movimientos_stock "
            "WHERE compra_id=? AND tipo IN ('entrada','salida')", (compra_id,)):
        signo = 1 if r['tipo'] == 'entrada' else -1
        out[r['producto_id']] = out.get(r['producto_id'], 0) + signo * float(r['cantidad'])
    return out


def editar_compra(compra_id, cab, items, usuario_id=None):
    """Edición COMPLETA de una compra ya registrada (cabecera, productos, cuotas), como
    si se volviera a llenar Nueva compra. En una transacción:
    - el stock se ajusta por la DIFERENCIA de cada producto (movimientos de entrada o
      salida «Edición compra #id»), y solo si la compra había sumado stock: las
      importadas del histórico nunca sumaron y siguen sin tocarlo;
    - una factura que espera sus productos no recibe productos por acá (los ingresa
      inventario en «Por detallar»), y en una factura de dos manos el total es el de la
      factura (`cab.total`), no la suma de los productos;
    - se conservan la naturaleza, el gasto fijo y el cargo recurrente de origen."""
    items = items or []
    moneda, tc = _moneda_de(cab)
    despacho = round(float(cab.get('costo_despacho') or 0), 2)
    importacion = round(float(cab.get('costo_importacion') or 0), 2)
    if 'periodo' in cab and _norm(cab.get('periodo')) and not _periodo(cab.get('periodo')):
        raise ValueError('Mes no válido (AAAA-MM)')
    ahora = ahora_cl().isoformat(timespec='seconds')
    con = _conn()
    try:
        con.execute('BEGIN IMMEDIATE')
        actual = _row(con.execute('SELECT * FROM compras WHERE id=?', (compra_id,)).fetchone())
        if not actual:
            raise ValueError('Compra no encontrada')
        estado = actual.get('detalle_estado')
        if estado == 'pendiente' and items:
            raise ValueError('Los productos de esta factura los ingresa inventario en '
                             '«📥 Por detallar».')
        fecha = _norm(cab.get('fecha')) or actual['fecha']
        cuotas, cuota_inicio = _cuotas_de({**cab, 'fecha': fecha})
        nuevo = {**actual, **cab}
        if estado == 'pendiente':
            _validar_detalle_pendiente(con, nuevo)
        tipo_gasto = cab.get('tipo_gasto') if cab.get('tipo_gasto') in TIPOS_GASTO \
            else actual.get('tipo_gasto') or 'variable'

        norm_items, subtotal = _normalizar_items(items)
        if norm_items and not estado:
            total = round(subtotal + despacho, 2)
        else:
            base = round(float(cab.get('total') or 0), 2)
            if base <= 0:
                raise ValueError('Ingresa el total de la factura' if estado
                                 else 'La compra no tiene productos ni monto')
            total = round(base + despacho, 2)
        total_clp = _total_clp(total, tc, importacion)

        # ¿Esta compra mueve stock? Sí si ya lo había sumado, o si era un gasto sin
        # productos registrado en el sistema (al agregarle productos, suman como en una
        # compra nueva). Las del histórico ([hist]) nunca.
        aplicado = _stock_aplicado(con, compra_id)
        viejos = con.execute('SELECT COUNT(*) FROM compra_items WHERE compra_id=?',
                             (compra_id,)).fetchone()[0]
        hist = (actual.get('notas') or '').startswith('[hist]')
        mueve_stock = bool(aplicado) or (not viejos and not hist and estado != 'pendiente')

        notas = _norm(cab.get('notas'))
        if hist and not (notas or '').startswith('[hist]'):
            notas = ('[hist] ' + (notas or '')).strip()   # la reimportación la reconoce así
        con.execute(
            'UPDATE compras SET fecha=?,proveedor_id=?,tipo_doc=?,nro_doc=?,forma_pago=?,'
            'tipo_gasto=?,categoria_id=?,moneda=?,tipo_cambio=?,costo_despacho=?,'
            'costo_importacion=?,total=?,total_clp=?,notas=?,foto_path=?,cuotas=?,'
            'cuota_inicio=? WHERE id=?',
            (fecha, cab.get('proveedor_id'), cab.get('tipo_doc'), _norm(cab.get('nro_doc')),
             cab.get('forma_pago'), tipo_gasto, cab.get('categoria_id') or None, moneda, tc,
             despacho, importacion, total, total_clp, notas,
             cab.get('foto_path') if 'foto_path' in cab else actual.get('foto_path'),
             cuotas, cuota_inicio, compra_id))
        if 'periodo' in cab:
            con.execute('UPDATE compras SET periodo=? WHERE id=?',
                        (_periodo(cab.get('periodo')) or None, compra_id))

        if estado != 'pendiente':
            antes = {r[0] for r in con.execute(
                'SELECT producto_id FROM compra_items WHERE compra_id=?', (compra_id,))}
            con.execute('DELETE FROM compra_items WHERE compra_id=?', (compra_id,))
            nuevas = {}
            for n in norm_items:
                _insertar_item(con, compra_id, n)
                nuevas[n[0]] = nuevas.get(n[0], 0) + n[2]
            if mueve_stock:
                for pid in set(aplicado) | set(nuevas):
                    delta = round(nuevas.get(pid, 0) - aplicado.get(pid, 0), 6)
                    if not delta:
                        continue
                    con.execute(
                        'INSERT INTO movimientos_stock(producto_id,tipo,cantidad,motivo,'
                        'compra_id,usuario_id,creado) VALUES(?,?,?,?,?,?,?)',
                        (pid, 'entrada' if delta > 0 else 'salida', abs(delta),
                         f'Edición compra #{compra_id}', compra_id, usuario_id, ahora))
                    con.execute('UPDATE productos SET stock_actual=stock_actual+? WHERE id=?',
                                (delta, pid))
                _resolver_pendientes(con, [pid for pid in nuevas if pid not in antes],
                                     compra_id, ahora)
        con.commit()
        return {'total': total, 'total_clp': total_clp, 'moneda': moneda,
                'stock': 'ajustado' if mueve_stock and estado != 'pendiente' else 'sin cambios'}
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def eliminar_compra(compra_id):
    """Borra una compra y REVIERTE el stock que había sumado (registra la reversión
    como movimiento de ajuste para dejar rastro)."""
    ahora = ahora_cl().isoformat(timespec='seconds')
    con = _conn()
    try:
        compra = con.execute('SELECT fecha,suscripcion_id FROM compras WHERE id=?',
                             (compra_id,)).fetchone()
        # Si nació de un cargo recurrente, liberar 'ultima_generada' de ESE mes para que
        # el barrido diario la vuelva a generar (si no, la suscripción cree que ya cobró).
        if compra and compra['suscripcion_id']:
            mes = (compra['fecha'] or '')[:7]
            con.execute("UPDATE suscripciones SET ultima_generada=NULL "
                       "WHERE id=? AND ultima_generada=?", (compra['suscripcion_id'], mes))
        # Solo se revierte lo que la compra SUMÓ (sus movimientos). Las importadas del
        # histórico nunca sumaron stock: restarles los ítems dejaba el stock bajo cero.
        for pid, cant in _stock_aplicado(con, compra_id).items():
            if not cant:
                continue
            con.execute('UPDATE productos SET stock_actual=stock_actual-? WHERE id=?',
                        (cant, pid))
            con.execute(
                'INSERT INTO movimientos_stock(producto_id,tipo,cantidad,motivo,creado) '
                'VALUES(?,?,?,?,?)',
                (pid, 'ajuste', cant, f'Reversión por borrado de compra #{compra_id}', ahora))
        # Desacoplar los movimientos de la compra (mantiene el historial del libro
        # mayor, pero libera la FK para poder borrar la compra).
        con.execute('UPDATE movimientos_stock SET compra_id=NULL WHERE compra_id=?', (compra_id,))
        # Si esta compra había resuelto una solicitud pendiente (auto-resolución al
        # comprar), al borrarla esa solicitud vuelve a quedar pendiente — ya no está
        # comprada de verdad. Si no, la FK de pendientes_compra.compra_id bloquea el DELETE.
        # Si antes estaba 'pedido', vuelve a 'pedido'.
        con.execute("UPDATE pendientes_compra SET estado=CASE WHEN pedido_en IS NULL "
                    "THEN 'pendiente' ELSE 'pedido' END, compra_id=NULL, "
                    "resuelto=NULL WHERE compra_id=? AND estado='comprado'", (compra_id,))
        con.execute('DELETE FROM compra_items WHERE compra_id=?', (compra_id,))
        con.execute('DELETE FROM compras WHERE id=?', (compra_id,))
        con.commit()
    finally:
        con.close()


# ══════════════════════════════════════════════════════════════════════════════
# STOCK — movimientos, salidas por escaneo, alertas
# ══════════════════════════════════════════════════════════════════════════════

def registrar_movimiento(prod_id, tipo, cantidad, motivo='', usuario_id=None):
    """Registra una entrada/salida/ajuste y actualiza el stock_actual.
    tipo 'salida' resta; 'entrada' suma; 'ajuste' FIJA el stock al valor 'cantidad'."""
    cantidad = float(cantidad)
    ahora = ahora_cl().isoformat(timespec='seconds')
    con = _conn()
    try:
        p = con.execute('SELECT stock_actual FROM productos WHERE id=?', (prod_id,)).fetchone()
        if not p:
            raise ValueError('Producto no encontrado')
        motivo = _norm(motivo)
        if tipo == 'entrada':
            delta = cantidad
        elif tipo == 'salida':
            delta = -cantidad
        elif tipo == 'ajuste':
            # 'ajuste' deja el stock EXACTAMENTE en 'cantidad' (inventario físico).
            delta = cantidad - p['stock_actual']
            # El historial guarda el valor FIJADO, no el delta: sin esta nota no se
            # entendería si el ajuste subió o bajó el stock.
            nota = f"de {_fmt_cant(p['stock_actual'])} a {_fmt_cant(cantidad)}"
            motivo = f'{motivo} ({nota})' if motivo else f'Ajuste {nota}'
        else:
            raise ValueError('Tipo de movimiento inválido')
        con.execute(
            'INSERT INTO movimientos_stock(producto_id,tipo,cantidad,motivo,usuario_id,creado) '
            'VALUES(?,?,?,?,?,?)',
            (prod_id, tipo, abs(cantidad) if tipo != 'ajuste' else cantidad,
             motivo, usuario_id, ahora))
        con.execute('UPDATE productos SET stock_actual=stock_actual+? WHERE id=?',
                    (delta, prod_id))
        con.commit()
        nuevo = con.execute('SELECT stock_actual FROM productos WHERE id=?',
                            (prod_id,)).fetchone()['stock_actual']
        return nuevo
    finally:
        con.close()


def salida_por_codigo(codigo, cantidad=1, motivo='Consumo', usuario_id=None):
    """Descuenta stock a partir de un código escaneado. Devuelve (producto, nuevo_stock)
    o (None, None) si el código no está mapeado a ningún producto."""
    prod = producto_por_codigo(codigo)
    if not prod:
        return None, None
    nuevo = registrar_movimiento(prod['id'], 'salida', cantidad, motivo, usuario_id)
    return prod, nuevo


def movimientos_producto(prod_id, limite=100):
    con = _conn()
    try:
        return _rows(con.execute(
            'SELECT m.*, u.nombre AS usuario_nombre FROM movimientos_stock m '
            'LEFT JOIN usuarios u ON u.id=m.usuario_id '
            'WHERE m.producto_id=? ORDER BY m.creado DESC LIMIT ?', (prod_id, limite)))
    finally:
        con.close()


def productos_bajo_minimo():
    """Productos cuyo stock cayó al mínimo o por debajo (mínimo > 0)."""
    con = _conn()
    try:
        return _rows(con.execute(
            'SELECT * FROM productos WHERE archivado=0 AND stock_minimo>0 '
            'AND stock_actual<=stock_minimo ORDER BY nombre'))
    finally:
        con.close()


# ══════════════════════════════════════════════════════════════════════════════
# SOLICITUDES DE COMPRA (pendientes por comprar + sugerencias por consumo)
# ══════════════════════════════════════════════════════════════════════════════

def consumo_diario(prod_id, ventana_dias=90):
    """Estima el consumo diario de un producto a partir de sus SALIDAS de stock (que
    son el consumo real). rate = total salido / días transcurridos desde la 1ª salida
    (tope: ventana_dias). Devuelve dict con rate, total, días y nº de muestras."""
    con = _conn()
    try:
        desde = (ahora_cl().date() - timedelta(days=ventana_dias)).isoformat()
        rows = con.execute(
            "SELECT cantidad, creado FROM movimientos_stock "
            "WHERE producto_id=? AND tipo='salida' AND substr(creado,1,10)>=? "
            "ORDER BY creado", (prod_id, desde)).fetchall()
    finally:
        con.close()
    if not rows:
        return {'rate': 0.0, 'total': 0.0, 'dias': 0, 'muestras': 0}
    total = sum(r['cantidad'] for r in rows)
    try:
        prim = date.fromisoformat(rows[0]['creado'][:10])
    except ValueError:
        prim = ahora_cl().date()
    span = max(1, min((ahora_cl().date() - prim).days, ventana_dias))
    return {'rate': total / span, 'total': total, 'dias': span, 'muestras': len(rows)}


def sugerir_cantidad(prod_id, cobertura_dias=60):
    """Sugiere cuánto comprar de un producto para cubrir 'cobertura_dias' de consumo.
    Si hay historial de salidas: cantidad = consumo*cobertura − stock actual. Si no,
    cae al historial de compras (última cantidad) o al doble del mínimo."""
    prod = obtener_producto(prod_id) or {}
    stock = prod.get('stock_actual', 0) or 0
    minimo = prod.get('stock_minimo', 0) or 0
    cons = consumo_diario(prod_id)
    rate = cons['rate']
    if rate > 0:
        sugerida = math.ceil(max(0, rate * cobertura_dias - stock))
        base = f'consumo ~{round(rate * 30, 1)}/mes ({cons["muestras"]} salidas)'
        dias_rest = round(stock / rate) if rate > 0 else None
    else:
        ult = ultima_compra_producto(prod_id)
        if ult and ult.get('cantidad'):
            sugerida = math.ceil(ult['cantidad'])
            base = 'según última compra'
        elif minimo > 0:
            sugerida = math.ceil(max(minimo * 2 - stock, minimo))
            base = 'según stock mínimo'
        else:
            sugerida = 1
            base = 'sin historial'
        dias_rest = None
    return {'cantidad': sugerida, 'rate_mensual': round(rate * 30, 2), 'base': base,
            'dias_restantes': dias_rest, 'stock_actual': stock}


def productos_sugeridos(cobertura_dias=60):
    """Lista de productos que el sistema sugiere comprar, por stock bajo el mínimo o
    por proyección de quiebre (días de stock restantes < media cobertura). Excluye los
    que ya tienen una solicitud pendiente. Ordenado por urgencia."""
    pendientes_ids = {p['producto_id'] for e in ('pendiente', 'pedido')
                      for p in listar_pendientes(e)}
    out = []
    for p in listar_productos():
        if p['id'] in pendientes_ids:
            continue
        stock = p['stock_actual'] or 0
        minimo = p['stock_minimo'] or 0
        cons = consumo_diario(p['id'])
        rate = cons['rate']
        dias_rest = (stock / rate) if rate > 0 else None
        razones, urgencia = [], 0.0
        if minimo > 0 and stock <= minimo:
            razones.append('stock bajo el mínimo'); urgencia += 100
        if dias_rest is not None and dias_rest < cobertura_dias / 2:
            razones.append(f'~{round(dias_rest)} días de stock')
            urgencia += (cobertura_dias / 2 - dias_rest)
        if not razones:
            continue
        sug = sugerir_cantidad(p['id'], cobertura_dias)
        out.append({
            'producto_id': p['id'], 'nombre': p['nombre'], 'unidad': p['unidad'],
            'stock_actual': stock, 'stock_minimo': minimo,
            'cantidad_sugerida': sug['cantidad'], 'rate_mensual': sug['rate_mensual'],
            'dias_restantes': (round(dias_rest) if dias_rest is not None else None),
            'razon': ' · '.join(razones), 'urgencia': round(urgencia, 1)})
    out.sort(key=lambda x: -x['urgencia'])
    return out


def _cant_pedida(v):
    """Cantidad pedida, o None = «queda poco, que decida quien compra» (vacío o 0)."""
    if v is None or v == '':
        return None
    v = float(v)
    if not 0 <= v < 1e6:                 # también deja fuera nan
        raise ValueError('La cantidad no es válida')
    return v or None


def crear_solicitud(items, usuario_id=None, nota=''):
    """Registra lo que pide una persona. items: [{producto_id, cantidad, motivo?, nota?,
    urgente?}]; sin cantidad = «queda poco».
    Un producto pendiente = una fila que SUMA lo que pidió cada persona (pedidos_personas):
    el segundo pedido no borra el primero. Si la misma persona lo pide de nuevo, corrige el
    suyo. Lo que ya está PEDIDO se salta: viene en camino. Devuelve cuántos quedaron."""
    items = [i for i in items or [] if i.get('producto_id')]
    if not items:
        raise ValueError('La solicitud no tiene productos')
    # Fuera de la transacción: sugerir_cantidad abre su propia conexión.
    items = [(int(i['producto_id']), _cant_pedida(i.get('cantidad')), i) for i in items]
    sugeridas = {pid: sugerir_cantidad(pid)['cantidad'] or 1 for pid, c, _ in items if c is None}
    ahora = ahora_cl().isoformat(timespec='seconds')
    con = _conn()
    n = 0
    try:
        con.execute('BEGIN IMMEDIATE')
        for pid, cant, it in items:
            if not con.execute('SELECT 1 FROM productos WHERE id=? AND archivado=0', (pid,)).fetchone():
                raise ValueError('Ese producto ya no está en el catálogo')
            if con.execute("SELECT 1 FROM pendientes_compra WHERE producto_id=? AND estado='pedido'",
                           (pid,)).fetchone():
                continue
            motivo = it.get('motivo') if it.get('motivo') in ('manual', 'stock_bajo', 'reposicion') else 'manual'
            nota_it = (_norm(it.get('nota')) or _norm(nota))[:300]
            pend = _sumar_a_pendiente(con, pid, cant, sugeridas.get(pid), usuario_id, motivo, nota_it, ahora)
            valores = (cant, 1 if it.get('urgente') else 0, nota_it)
            mia = con.execute('SELECT id FROM pedidos_personas WHERE pendiente_id=? AND usuario_id IS ? '
                              'AND anulado=0', (pend, usuario_id)).fetchone()
            if mia:
                con.execute('UPDATE pedidos_personas SET cantidad=?,urgente=?,nota=? WHERE id=?',
                            valores + (mia['id'],))
            else:
                con.execute('INSERT INTO pedidos_personas(cantidad,urgente,nota,pendiente_id,usuario_id,'
                            'creado) VALUES(?,?,?,?,?,?)', valores + (pend, usuario_id, ahora))
            n += 1
        con.commit()
    finally:
        con.close()
    return n


def _sumar_a_pendiente(con, pid, cant, sugerida, usuario_id, motivo, nota, ahora):
    """Deja `cant` sumada en la fila pendiente del producto (la crea si no hay) y devuelve
    su id. Si esa persona ya había pedido, se reemplaza SU parte: la cantidad que ajustó
    quien compra se respeta y solo se mueve la diferencia."""
    ex = con.execute("SELECT * FROM pendientes_compra WHERE producto_id=? AND estado='pendiente'",
                     (pid,)).fetchone()
    if not ex:
        return con.execute(
            'INSERT INTO pendientes_compra(producto_id,cantidad_sugerida,sin_cantidad,motivo,nota,'
            'estado,solicitado_por,creado) VALUES(?,?,?,?,?,?,?,?)',
            (pid, sugerida if cant is None else cant, 1 if cant is None else 0, motivo, nota,
             'pendiente', usuario_id, ahora)).lastrowid
    antes = con.execute('SELECT cantidad FROM pedidos_personas WHERE pendiente_id=? AND usuario_id IS ? '
                        'AND anulado=0', (ex['id'], usuario_id)).fetchone()
    _mover_cantidad(con, ex, (antes and antes['cantidad']) or 0, cant)
    return ex['id']


def _mover_cantidad(con, pend, antes, ahora):
    """Cambia en la fila la parte de una persona: `antes` -> `ahora` (None = sin cantidad)."""
    if pend['sin_cantidad']:
        total = ahora                    # lo que había era una sugerencia, no un pedido
    else:
        total = round((pend['cantidad_sugerida'] or 0) - antes + (ahora or 0), 4)
    if total and total > 0:
        con.execute('UPDATE pendientes_compra SET cantidad_sugerida=?, sin_cantidad=0 WHERE id=?',
                    (total, pend['id']))
    elif not pend['sin_cantidad']:
        con.execute('UPDATE pendientes_compra SET sin_cantidad=1 WHERE id=?', (pend['id'],))


def listar_pendientes(estado='pendiente'):
    con = _conn()
    try:
        return _rows(con.execute(
            'SELECT pc.*, p.nombre AS producto_nombre, p.unidad, p.stock_actual, '
            'p.stock_minimo, u.nombre AS solicitante '
            'FROM pendientes_compra pc JOIN productos p ON p.id=pc.producto_id '
            'LEFT JOIN usuarios u ON u.id=pc.solicitado_por '
            'WHERE pc.estado=? ORDER BY pc.creado DESC', (estado,)))
    finally:
        con.close()


def contar_pendientes():
    con = _conn()
    try:
        return con.execute(
            "SELECT (SELECT COUNT(*) FROM pendientes_compra WHERE estado='pendiente') + "
            "(SELECT COUNT(*) FROM pedidos_personas WHERE pendiente_id IS NULL AND anulado=0 "
            " AND descartado IS NULL) AS n").fetchone()['n']
    finally:
        con.close()


def cancelar_pendiente(pend_id):
    con = _conn()
    try:
        con.execute("UPDATE pendientes_compra SET estado='cancelado', resuelto=? "
                    "WHERE id=? AND estado='pendiente'",
                    (ahora_cl().isoformat(timespec='seconds'), pend_id))
        con.commit()
    finally:
        con.close()


def _resolver_pendientes(con, producto_ids, compra_id, ahora):
    """Marca como 'comprado' los pendientes de los productos recién comprados (se llama
    DENTRO de la transacción de crear_compra). Devuelve los ids de productos resueltos."""
    resueltos = []
    for pid in set(producto_ids):
        cur = con.execute("UPDATE pendientes_compra SET estado='comprado', resuelto=?, "
                          "compra_id=? WHERE producto_id=? AND estado IN ('pendiente','pedido')",
                          (ahora, compra_id, pid))
        if cur.rowcount:
            resueltos.append(pid)
    return resueltos


# ══════════════════════════════════════════════════════════════════════════════
# COLA DE IMPRESIÓN (etiquetas para el agente en el PC de la clínica)
# ══════════════════════════════════════════════════════════════════════════════

def encolar_impresion(prod_id, codigo, cantidad=1):
    con = _conn()
    try:
        cur = con.execute(
            'INSERT INTO cola_impresion(producto_id,codigo,cantidad,estado,creado) '
            'VALUES(?,?,?,?,?)',
            (prod_id, _norm(codigo), int(cantidad or 1), 'pendiente',
             ahora_cl().isoformat(timespec='seconds')))
        con.commit()
        return cur.lastrowid
    finally:
        con.close()


def cola_pendiente():
    """Trabajos de etiqueta pendientes, con nombre de producto (para el agente)."""
    con = _conn()
    try:
        return _rows(con.execute(
            'SELECT ci.*, p.nombre AS producto_nombre, p.unidad '
            'FROM cola_impresion ci JOIN productos p ON p.id=ci.producto_id '
            "WHERE ci.estado='pendiente' ORDER BY ci.creado"))
    finally:
        con.close()


def marcar_impresion(job_id, estado='impreso'):
    con = _conn()
    try:
        con.execute('UPDATE cola_impresion SET estado=?, procesado=? WHERE id=?',
                    (estado, ahora_cl().isoformat(timespec='seconds'), job_id))
        con.commit()
    finally:
        con.close()


def cambiar_cantidad_impresion(job_id, cantidad):
    """Ajusta cuántas etiquetas pide un trabajo pendiente. 0 = quitarlo de la cola."""
    cantidad = int(cantidad or 0)
    if cantidad < 0 or cantidad > 500:
        raise ValueError('Cantidad inválida (0 a 500)')
    if cantidad == 0:
        marcar_impresion(job_id, 'cancelado')
        return
    con = _conn()
    try:
        con.execute("UPDATE cola_impresion SET cantidad=? WHERE id=? AND estado='pendiente'",
                    (cantidad, job_id))
        con.commit()
    finally:
        con.close()


# ══════════════════════════════════════════════════════════════════════════════
# HOJAS DE STICKERS (impresora común, en vez de la etiquetadora térmica)
# ══════════════════════════════════════════════════════════════════════════════
#
# La cola de etiquetas (cola_impresion) se imprime desde el navegador sobre hojas
# carta de stickers. El problema que resuelve: una hoja a medio usar tiene huecos
# gastados, así que el sistema RECUERDA qué posiciones de la hoja abierta ya se
# usaron y reparte las etiquetas nuevas solo en las libres (izquierda→derecha,
# arriba→abajo). Si no alcanzan, sigue en hojas nuevas.
#
# Las posiciones se marcan usadas SOLO cuando la persona confirma que la impresión
# salió bien (si la impresora se trabó, no se "gastan" stickers que siguen en blanco).
# La confirmación lleva una firma del plan: si entre la vista previa y la
# confirmación alguien agregó etiquetas a la cola, se rechaza (se marcarían
# posiciones que no corresponden).

# Formato por defecto: Demarka 7001 (Adetec) — 66 etiquetas de 35×25 mm en hoja
# carta, 6 columnas × 11 filas sin separación. Márgenes tomados de la plantilla
# oficial del fabricante: superior 0 mm, lateral 2,95 mm (6×35=210 de 215,9).
# Con margen superior 0 la primera fila queda pegada al borde, donde casi ninguna
# impresora imprime: el contenido de cada etiqueta respeta una "zona segura" de
# 4,2 mm desde el borde de la hoja (ver htmlEtiquetas en compras.js).
FORMATO_ETIQUETAS_DEFAULT = {
    'nombre': 'Demarka 7001 · 66 etiquetas de 35×25 mm (carta)',
    'hoja_ancho': 215.9, 'hoja_alto': 279.4,
    'columnas': 6, 'filas': 11,
    'ancho': 35.0, 'alto': 25.0,
    'margen_izq': 2.95, 'margen_sup': 0.0,
    'paso_x': 35.0, 'paso_y': 25.0,
    # Calibración de ESA impresora (mm): + mueve a la derecha / hacia abajo.
    'ajuste_x': 0.0, 'ajuste_y': 0.0,
}
_LIMITES_FORMATO = {   # campo: (mínimo, máximo)
    'hoja_ancho': (50, 450), 'hoja_alto': (50, 450),
    'columnas': (1, 20), 'filas': (1, 60),
    'ancho': (5, 300), 'alto': (5, 300),
    'margen_izq': (0, 100), 'margen_sup': (0, 100),
    'paso_x': (5, 300), 'paso_y': (5, 300),
    'ajuste_x': (-20, 20), 'ajuste_y': (-20, 20),
}


def formato_etiquetas():
    con = _conn()
    try:
        r = con.execute('SELECT datos FROM etiquetas_config WHERE id=1').fetchone()
    finally:
        con.close()
    fmt = dict(FORMATO_ETIQUETAS_DEFAULT)
    if r:
        try:
            fmt.update({k: v for k, v in json.loads(r['datos']).items() if k in fmt})
        except ValueError:
            pass
    fmt['columnas'], fmt['filas'] = int(fmt['columnas']), int(fmt['filas'])
    fmt['total'] = fmt['columnas'] * fmt['filas']
    return fmt


def guardar_formato_etiquetas(campos, restaurar=False):
    """Guarda formato/calibración. restaurar=True vuelve al formato Demarka 7001."""
    fmt = dict(FORMATO_ETIQUETAS_DEFAULT) if restaurar else formato_etiquetas()
    fmt.pop('total', None)
    for k, v in (campos or {}).items():
        if k == 'nombre':
            fmt['nombre'] = _norm(v)[:80] or fmt['nombre']
            continue
        if k not in _LIMITES_FORMATO:
            continue
        try:
            v = float(v)
        except (TypeError, ValueError):
            raise ValueError(f'Valor inválido para {k}')
        lo, hi = _LIMITES_FORMATO[k]
        if not (lo <= v <= hi):
            raise ValueError(f'{k} debe estar entre {lo} y {hi}')
        fmt[k] = int(v) if k in ('columnas', 'filas') else round(v, 2)
    con = _conn()
    try:
        con.execute('INSERT OR REPLACE INTO etiquetas_config(id,datos) VALUES(1,?)',
                    (json.dumps(fmt, ensure_ascii=False),))
        con.commit()
    finally:
        con.close()
    return formato_etiquetas()


def _hoja_abierta(con, total):
    """Devuelve (id, set de usadas) de la hoja abierta; la crea si no hay.
    Posiciones fuera de rango (si se cambió el formato a uno más chico) se ignoran."""
    r = con.execute('SELECT id, usadas FROM hojas_etiquetas WHERE abierta=1 '
                    'ORDER BY id DESC LIMIT 1').fetchone()
    if not r:
        cur = con.execute('INSERT INTO hojas_etiquetas(usadas,abierta,creado) VALUES(?,1,?)',
                          ('[]', ahora_cl().isoformat(timespec='seconds')))
        return cur.lastrowid, set()
    try:
        usadas = {int(p) for p in json.loads(r['usadas'] or '[]')}
    except (ValueError, TypeError):
        usadas = set()
    return r['id'], {p for p in usadas if 0 <= p < total}


def hoja_actual():
    fmt = formato_etiquetas()
    con = _conn()
    try:
        hid, usadas = _hoja_abierta(con, fmt['total'])
        con.commit()
    finally:
        con.close()
    return {'id': hid, 'usadas': sorted(usadas), 'total': fmt['total'],
            'libres': fmt['total'] - len(usadas)}


def marcar_posiciones(posiciones, usada=True):
    """Marca a mano posiciones de la hoja abierta como usadas o libres (p. ej. al
    empezar a usar una hoja que ya venía gastada)."""
    fmt = formato_etiquetas()
    try:
        pos = {int(p) for p in (posiciones or [])}
    except (TypeError, ValueError):
        raise ValueError('Posiciones inválidas')
    if any(p < 0 or p >= fmt['total'] for p in pos):
        raise ValueError(f'Las posiciones van de 1 a {fmt["total"]}')
    con = _conn()
    try:
        hid, usadas = _hoja_abierta(con, fmt['total'])
        usadas = (usadas | pos) if usada else (usadas - pos)
        con.execute('UPDATE hojas_etiquetas SET usadas=? WHERE id=?',
                    (json.dumps(sorted(usadas)), hid))
        con.commit()
    finally:
        con.close()
    return hoja_actual()


def nueva_hoja():
    """Cierra la hoja abierta (aunque le queden huecos) y empieza una en blanco."""
    ahora = ahora_cl().isoformat(timespec='seconds')
    con = _conn()
    try:
        con.execute('UPDATE hojas_etiquetas SET abierta=0, cerrada=? WHERE abierta=1', (ahora,))
        con.execute('INSERT INTO hojas_etiquetas(usadas,abierta,creado) VALUES(?,1,?)',
                    ('[]', ahora))
        con.commit()
    finally:
        con.close()
    return hoja_actual()


def planificar_etiquetas():
    """Reparte la cola pendiente en las posiciones libres de la hoja abierta y, si no
    alcanza, en hojas nuevas. No modifica nada: es la vista previa.

    Devuelve {'paginas': [{'nueva': bool, 'usadas_previas': [...],
              'etiquetas': [{pos, codigo, nombre, unidad, job_id}]}],
              'total': n, 'hojas_nuevas': k, 'firma': '...'}"""
    fmt = formato_etiquetas()
    total = fmt['total']
    hoja = hoja_actual()
    cola = cola_pendiente()

    etiquetas = []
    for job in cola:
        for _ in range(max(0, int(job['cantidad'] or 0))):
            etiquetas.append({'codigo': job['codigo'], 'nombre': job['producto_nombre'],
                              'unidad': job.get('unidad') or '', 'job_id': job['id']})

    paginas = []
    usadas = set(hoja['usadas'])
    nueva = False
    i = 0
    while i < len(etiquetas):
        libres = [p for p in range(total) if p not in usadas]
        if not libres:                     # hoja llena → la siguiente es una en blanco
            usadas, nueva = set(), True
            continue
        pag = {'nueva': nueva, 'usadas_previas': sorted(usadas), 'etiquetas': []}
        for p in libres:
            if i >= len(etiquetas):
                break
            pag['etiquetas'].append({**etiquetas[i], 'pos': p})
            usadas.add(p)
            i += 1
        paginas.append(pag)
        usadas, nueva = set(), True        # lo que sobre va en hojas nuevas

    base = json.dumps({'hoja': hoja['id'], 'usadas': hoja['usadas'], 'total': total,
                       'cola': [(j['id'], j['cantidad']) for j in cola]}, sort_keys=True)
    return {'paginas': paginas, 'total': len(etiquetas),
            'hojas_nuevas': sum(1 for p in paginas if p['nueva']),
            'firma': hashlib.sha256(base.encode('utf-8')).hexdigest()[:16]}


def confirmar_etiquetas(firma):
    """La persona confirmó que la impresión salió bien: marca como usadas las
    posiciones impresas (cerrando las hojas que se llenaron) y saca los trabajos de
    la cola. Rechaza si la cola o la hoja cambiaron desde la vista previa."""
    plan = planificar_etiquetas()
    if not plan['total']:
        raise ValueError('No hay etiquetas por imprimir')
    if firma != plan['firma']:
        raise ValueError('La cola o la hoja cambiaron desde la vista previa. '
                         'Vuelve a revisar antes de imprimir.')
    total = formato_etiquetas()['total']
    ahora = ahora_cl().isoformat(timespec='seconds')
    con = _conn()
    try:
        hid, _ = _hoja_abierta(con, total)
        for pag in plan['paginas']:
            if pag['nueva']:
                con.execute('UPDATE hojas_etiquetas SET abierta=0, cerrada=? WHERE id=?',
                            (ahora, hid))
                hid = con.execute('INSERT INTO hojas_etiquetas(usadas,abierta,creado) '
                                  'VALUES(?,1,?)', ('[]', ahora)).lastrowid
            usadas = sorted(set(pag['usadas_previas']) | {e['pos'] for e in pag['etiquetas']})
            con.execute('UPDATE hojas_etiquetas SET usadas=? WHERE id=?',
                        (json.dumps(usadas), hid))
            if len(usadas) >= total:       # llena: se cierra; la próxima vez abre una nueva
                con.execute('UPDATE hojas_etiquetas SET abierta=0, cerrada=? WHERE id=?',
                            (ahora, hid))
        for jid in {e['job_id'] for pag in plan['paginas'] for e in pag['etiquetas']}:
            con.execute("UPDATE cola_impresion SET estado='impreso', procesado=? "
                        "WHERE id=? AND estado='pendiente'", (ahora, jid))
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()
    return {'impresas': plan['total'], 'hoja': hoja_actual()}


# ══════════════════════════════════════════════════════════════════════════════
# REPORTES
# ══════════════════════════════════════════════════════════════════════════════

def resumen_gastos(desde=None, hasta=None, ambito=None):
    """Agrega el gasto por mes, categoría, proveedor, tipo y ÁMBITO. TODO en CLP (usa
    total_clp) para que las compras en dólares e importaciones sumen correcto.
    ambito='operacion'|'administracion' acota el informe a ese grupo de gastos
    (insumos/materiales vs sueldos/impuestos)."""
    con = _conn()
    try:
        cond, vals = [], []
        if desde:
            cond.append('c.fecha>=?'); vals.append(desde)
        if hasta:
            cond.append('c.fecha<=?'); vals.append(hasta)
        if ambito in AMBITOS:
            cond.append('(SELECT ambito FROM categorias WHERE id=c.categoria_id) = ?')
            vals.append(ambito)
        # Lo que NO es gasto del mes (inversiones, ahorros, duplicados) se informa
        # aparte y no entra en ningún total. Ver NATURALEZAS.
        where_todo = (' WHERE ' + ' AND '.join(cond)) if cond else ''
        cond = cond + [_SQL_ES_GASTO]
        where = ' WHERE ' + ' AND '.join(cond)
        # total_clp puede ser 0 en filas viejas antes de la migración → cae a total.
        M = 'CASE WHEN c.total_clp>0 THEN c.total_clp ELSE c.total END'
        fuera = {r['naturaleza']: {'total': round(r['t'] or 0), 'n': r['n']} for r in con.execute(
            _SQL_CUOTAS + f"SELECT COALESCE(c.naturaleza,'gasto') AS naturaleza, SUM({M}) AS t, COUNT(DISTINCT c.id) AS n "
            f"FROM _gc c{where_todo} GROUP BY 1", vals) if r['naturaleza'] != 'gasto'}
        # Etiqueta de ámbito: sin categoría se muestra aparte para no mezclarlo.
        A = ("COALESCE((SELECT ambito FROM categorias WHERE id=c.categoria_id),"
             "'sin_categoria')")

        total = con.execute(_SQL_CUOTAS + f'SELECT COALESCE(SUM({M}),0) AS t, COUNT(DISTINCT c.id) AS n '
                            f'FROM _gc c{where}', vals).fetchone()

        por_mes = _rows(con.execute(
            _SQL_CUOTAS + f"SELECT substr(c.fecha,1,7) AS mes, SUM({M}) AS total, COUNT(DISTINCT c.id) AS n "
            f"FROM _gc c{where} GROUP BY mes ORDER BY mes", vals))

        por_cat = _rows(con.execute(
            _SQL_CUOTAS + f"SELECT COALESCE(cat.nombre,'(sin categoría)') AS label, SUM({M}) AS total, "
            f"COUNT(DISTINCT c.id) AS n, COALESCE(cat.ambito,'sin_categoria') AS ambito "
            f"FROM _gc c LEFT JOIN categorias cat ON cat.id=c.categoria_id"
            f"{where} GROUP BY label ORDER BY total DESC", vals))

        por_prov = _rows(con.execute(
            _SQL_CUOTAS + f"SELECT COALESCE(pr.nombre,'(sin proveedor)') AS label, SUM({M}) AS total, "
            f"COUNT(DISTINCT c.id) AS n FROM _gc c LEFT JOIN proveedores pr ON pr.id=c.proveedor_id"
            f"{where} GROUP BY label ORDER BY total DESC", vals))

        por_tipo = _rows(con.execute(
            _SQL_CUOTAS + f"SELECT c.tipo_gasto AS label, SUM({M}) AS total, COUNT(DISTINCT c.id) AS n "
            f"FROM _gc c{where} GROUP BY c.tipo_gasto", vals))

        por_ambito = _rows(con.execute(
            _SQL_CUOTAS + f"SELECT {A} AS label, SUM({M}) AS total, COUNT(DISTINCT c.id) AS n "
            f"FROM _gc c{where} GROUP BY label ORDER BY total DESC", vals))

        return {
            'total': round(total['t'], 2),
            'n_compras': total['n'],
            'por_mes': por_mes,
            'por_categoria': por_cat,
            'por_proveedor': por_prov,
            'por_tipo': por_tipo,
            'por_ambito': por_ambito,
            # {naturaleza: {total, n}} de lo que quedó FUERA de los totales.
            'fuera_de_gastos': fuera,
        }
    finally:
        con.close()


def gasto_por_mes_ambito():
    """[{mes, ambito, total}] de TODA la historia, en CLP. Lo usa kpi.py para decidir
    si un mes tiene los gastos completos: compara la administración (sueldos,
    impuestos) de ese mes contra la de los meses anteriores, así que necesita la
    historia aunque el panel esté mirando un solo mes."""
    con = _conn()
    try:
        M = 'CASE WHEN c.total_clp>0 THEN c.total_clp ELSE c.total END'
        return _rows(con.execute(
            _SQL_CUOTAS + f"SELECT substr(c.fecha,1,7) AS mes, "
            f"COALESCE(cat.ambito,'sin_categoria') AS ambito, SUM({M}) AS total "
            f"FROM _gc c LEFT JOIN categorias cat ON cat.id=c.categoria_id "
            f"WHERE {_SQL_ES_GASTO} GROUP BY mes, ambito ORDER BY mes"))
    finally:
        con.close()


# ══ Naturaleza de una compra: ¿cuenta como gasto del mes? (2026-10-01) ════════
NATURALEZAS = {
    'gasto':     'Gasto del mes',
    'inversion': 'Inversión (equipos: se usa por años)',
    'no_gasto':  'No es gasto (ahorro, préstamo, traspaso)',
    'duplicado': 'Duplicado (ya está anotado en otra compra)',
}
# Lo único que suma en los totales de gasto (Reportes, KPIs, reporte semanal).
_SQL_ES_GASTO = "COALESCE(c.naturaleza,'gasto')='gasto'"


def marcar_naturaleza(compra_id, naturaleza, nota=''):
    """Marca una compra como gasto, inversión, no-gasto o duplicado. NO la borra: sigue
    en el historial (con su detalle de productos y su foto) y se puede volver a
    'gasto'. ⚠️ Un 'duplicado' se excluye de todo; una 'inversion' se informa aparte."""
    if naturaleza not in NATURALEZAS:
        raise ValueError('Naturaleza no válida')
    con = _conn()
    try:
        cur = con.execute('UPDATE compras SET naturaleza=?, naturaleza_nota=? WHERE id=?',
                          (naturaleza, _norm(nota)[:300] or None, compra_id))
        if not cur.rowcount:
            raise ValueError('Compra no encontrada')
        con.commit()
    finally:
        con.close()


def corregir_item(item_id, cantidad=None, precio_unitario=None):
    """Corrige la cantidad o el precio de un ítem ya registrado (un error de tipeo: el
    Excel de inventario anotó «100» láminas como 100 CAJAS) y recalcula el total.
    Si el ítem sumó stock al registrarse, el stock se ajusta por la diferencia; las
    compras importadas del histórico nunca sumaron stock, así que ahí no se toca.
    En una factura de dos manos el total es el de la factura y no se recalcula."""
    con = _conn()
    try:
        con.execute('BEGIN IMMEDIATE')
        it = _row(con.execute('SELECT * FROM compra_items WHERE id=?', (item_id,)).fetchone())
        if not it:
            raise ValueError('Ítem no encontrado')
        cant = float(cantidad) if cantidad not in (None, '') else float(it['cantidad'])
        precio = (float(precio_unitario) if precio_unitario not in (None, '')
                  else float(it['precio_unitario']))
        if cant <= 0 or precio < 0:
            raise ValueError('Cantidad o precio no válidos')
        # Corrige en unidades; si el ítem venía por paquetes, ese dato ya no calzaría.
        con.execute('UPDATE compra_items SET cantidad=?, precio_unitario=?, subtotal=?, '
                    'paquetes=NULL, por_paquete=NULL WHERE id=?',
                    (cant, precio, round(cant * precio, 2), item_id))
        c = _row(con.execute('SELECT * FROM compras WHERE id=?', (it['compra_id'],)).fetchone())
        if not c.get('detalle_estado'):
            s = con.execute('SELECT COALESCE(SUM(subtotal),0) FROM compra_items WHERE compra_id=?',
                            (c['id'],)).fetchone()[0]
            total = round(s + float(c['costo_despacho'] or 0), 2)
            _, tc = _moneda_de(c)
            con.execute('UPDATE compras SET total=?, total_clp=? WHERE id=?',
                        (total, _total_clp(total, tc, float(c['costo_importacion'] or 0)), c['id']))
        delta = cant - float(it['cantidad'])
        if delta and it['producto_id']:
            mov = con.execute("SELECT id, cantidad FROM movimientos_stock WHERE compra_id=? "
                              "AND producto_id=? AND tipo='entrada' ORDER BY id LIMIT 1",
                              (c['id'], it['producto_id'])).fetchone()
            if mov:
                con.execute('UPDATE movimientos_stock SET cantidad=? WHERE id=?',
                            (float(mov['cantidad']) + delta, mov['id']))
                con.execute('UPDATE productos SET stock_actual=stock_actual+? WHERE id=?',
                            (delta, it['producto_id']))
        con.commit()
        tot = con.execute('SELECT total, total_clp FROM compras WHERE id=?', (c['id'],)).fetchone()
        return {'compra_id': c['id'], 'total': tot['total'], 'total_clp': tot['total_clp']}
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


# ══ Gastos fijos del mes (2026-10-01) ═════════════════════════════════════════
# Arriendo, gastos comunes, sueldos, PreviRed, PPM, honorarios del Dr. Vial,
# almuerzos del personal: salen TODOS los meses y nadie avisaba cuando faltaba
# anotar uno. Un mes sin arriendo se veía mucho más barato y el margen mentía.
# Cada gasto fijo se da por anotado en un mes si hay un pago de ese proveedor en ese
# mes (o uno registrado desde esta lista con ese período), y si de verdad no hubo, un
# administrador lo puede «omitir» con una nota. Solo lo ven los administradores.

def _periodo(p):
    """'2026-07' (o una fecha '2026-07-15') -> '2026-07'; otra cosa -> ''."""
    t = _norm(p)[:7]
    try:
        a, m = int(t[:4]), int(t[5:7])
    except ValueError:
        return ''
    return f'{a:04d}-{m:02d}' if len(t) == 7 and t[4] == '-' and 1 <= m <= 12 else ''


def _sumar_mes(p, n):
    a, m = int(p[:4]), int(p[5:7]) - 1 + n
    return f'{a + m // 12:04d}-{m % 12 + 1:02d}'


def crear_obligatorio(nombre, proveedor_id, categoria_id=None, monto_ref=0, desde='', notas=''):
    nombre = _norm(nombre)
    if not nombre:
        raise ValueError('Falta el nombre del gasto fijo')
    if not proveedor_id:
        raise ValueError('Falta el proveedor: es con lo que se reconoce el pago')
    desde = _periodo(desde) or _periodo(_hoy_cl())
    con = _conn()
    try:
        cur = con.execute(
            'INSERT INTO gastos_obligatorios(nombre,proveedor_id,categoria_id,monto_ref,desde,'
            'activo,notas,creado) VALUES(?,?,?,?,?,1,?,?)',
            (nombre, proveedor_id, categoria_id or None, round(float(monto_ref or 0), 2), desde,
             _norm(notas), ahora_cl().isoformat(timespec='seconds')))
        con.commit()
        return cur.lastrowid
    finally:
        con.close()


def actualizar_obligatorio(oid, campos):
    permit = {'nombre', 'proveedor_id', 'categoria_id', 'monto_ref', 'desde', 'activo', 'notas'}
    sets, vals = [], []
    for k, v in (campos or {}).items():
        if k not in permit:
            continue
        if k == 'desde':
            v = _periodo(v)
            if not v:
                raise ValueError('Mes de inicio no válido (AAAA-MM)')
        elif k == 'activo':
            v = 1 if v else 0
        elif k == 'monto_ref':
            v = round(float(v or 0), 2)
        elif k in ('nombre', 'notas'):
            v = _norm(v)
        sets.append(f'{k}=?')
        vals.append(v)
    if not sets:
        return
    con = _conn()
    try:
        con.execute(f'UPDATE gastos_obligatorios SET {",".join(sets)} WHERE id=?', vals + [oid])
        con.commit()
    finally:
        con.close()


def listar_obligatorios(incluir_inactivos=False):
    con = _conn()
    try:
        return _rows(con.execute(
            'SELECT o.*, pr.nombre AS proveedor_nombre, cat.nombre AS categoria_nombre '
            'FROM gastos_obligatorios o LEFT JOIN proveedores pr ON pr.id=o.proveedor_id '
            'LEFT JOIN categorias cat ON cat.id=o.categoria_id '
            + ('' if incluir_inactivos else 'WHERE o.activo=1 ') + 'ORDER BY o.nombre'))
    finally:
        con.close()


_SQL_PAGO_DE = ("FROM compras c WHERE COALESCE(c.naturaleza,'gasto') <> 'duplicado' "
                "AND COALESCE(c.periodo, substr(c.fecha,1,7)) = ? "
                "AND (c.obligatorio_id = ? OR (c.obligatorio_id IS NULL AND c.proveedor_id = ?))")


def _estado_de(con, o, periodo):
    pagos = _rows(con.execute(
        'SELECT c.id, c.fecha, CASE WHEN c.total_clp>0 THEN c.total_clp ELSE c.total END AS total '
        + _SQL_PAGO_DE + ' ORDER BY c.fecha', (periodo, o['id'], o['proveedor_id'])))
    om = _row(con.execute('SELECT nota, creado FROM obligatorios_omitidos '
                          'WHERE obligatorio_id=? AND periodo=?', (o['id'], periodo)).fetchone())
    estado = 'registrado' if pagos else ('omitido' if om else 'pendiente')
    return estado, pagos, om


def _ultimo_monto(con, o):
    r = con.execute(
        "SELECT CASE WHEN c.total_clp>0 THEN c.total_clp ELSE c.total END AS t FROM compras c "
        "WHERE COALESCE(c.naturaleza,'gasto') <> 'duplicado' "
        "AND (c.obligatorio_id = ? OR (c.obligatorio_id IS NULL AND c.proveedor_id = ?)) "
        "ORDER BY c.fecha DESC, c.id DESC LIMIT 1", (o['id'], o['proveedor_id'])).fetchone()
    return round(r['t']) if r else round(o['monto_ref'] or 0)


def estado_obligatorios(periodo):
    """Cada gasto fijo activo con su estado en ese mes: registrado | pendiente | omitido.
    Los que empiezan a exigirse después de ese mes no aparecen."""
    periodo = _periodo(periodo)
    if not periodo:
        raise ValueError('Mes no válido (AAAA-MM)')
    out = []
    con = _conn()
    try:
        for o in listar_obligatorios():
            if o['desde'] > periodo:
                continue
            estado, pagos, om = _estado_de(con, o, periodo)
            out.append({**o, 'estado': estado, 'pagos': pagos,
                        'pagado': round(sum(p['total'] or 0 for p in pagos)),
                        'omitido_nota': (om or {}).get('nota') or '',
                        'monto_sugerido': _ultimo_monto(con, o)})
    finally:
        con.close()
    return out


def obligatorios_atrasados(hoy=None):
    """[{obligatorio_id, nombre, periodo}] de los meses YA TERMINADOS que siguen sin
    anotar. El mes en curso no cuenta como atrasado: los sueldos se pagan a fin de mes."""
    mes_hoy = _periodo((hoy or ahora_cl().date()).isoformat())
    out = []
    con = _conn()
    try:
        for o in listar_obligatorios():
            p = o['desde']
            while p < mes_hoy:
                if _estado_de(con, o, p)[0] == 'pendiente':
                    out.append({'obligatorio_id': o['id'], 'nombre': o['nombre'], 'periodo': p})
                p = _sumar_mes(p, 1)
    finally:
        con.close()
    return out


def faltantes_por_mes(meses):
    """{mes: [nombres de gastos fijos sin anotar]} — lo usa kpi.py: un mes al que le
    falta el arriendo no puede entrar al margen."""
    out = {}
    con = _conn()
    try:
        obls = listar_obligatorios()
        for m in meses:
            faltan = [o['nombre'] for o in obls
                      if o['desde'] <= m and _estado_de(con, o, m)[0] == 'pendiente']
            if faltan:
                out[m] = faltan
    finally:
        con.close()
    return out


def registrar_obligatorio(oid, periodo, monto, fecha=None, forma_pago=None, notas='',
                          nro_doc='', usuario_id=None):
    """Anota el pago de un gasto fijo para ese mes: crea la compra (sin productos) con
    su proveedor y categoría, y la enlaza al gasto fijo y al mes que cubre."""
    periodo = _periodo(periodo)
    if not periodo:
        raise ValueError('Mes no válido (AAAA-MM)')
    o = next((x for x in listar_obligatorios(incluir_inactivos=True) if x['id'] == int(oid)), None)
    if not o:
        raise ValueError('Gasto fijo no encontrado')
    cid = crear_compra({'fecha': _norm(fecha) or _hoy_cl(), 'proveedor_id': o['proveedor_id'],
                        'categoria_id': o['categoria_id'], 'tipo_gasto': 'fijo',
                        'forma_pago': forma_pago, 'nro_doc': nro_doc, 'moneda': 'CLP',
                        'total': monto, 'notas': _norm(notas) or o['nombre']}, [],
                       usuario_id=usuario_id)
    con = _conn()
    try:
        con.execute('UPDATE compras SET obligatorio_id=?, periodo=? WHERE id=?', (o['id'], periodo, cid))
        con.commit()
    finally:
        con.close()
    return cid


def omitir_obligatorio(oid, periodo, nota='', usuario_id=None, deshacer=False):
    """«Este mes no hubo» (o se pagó junto con otro mes): saca el gasto fijo de los
    pendientes de ese mes, con una nota de por qué. Se puede deshacer."""
    periodo = _periodo(periodo)
    if not periodo:
        raise ValueError('Mes no válido (AAAA-MM)')
    con = _conn()
    try:
        if deshacer:
            con.execute('DELETE FROM obligatorios_omitidos WHERE obligatorio_id=? AND periodo=?',
                        (oid, periodo))
        else:
            if not _norm(nota):
                raise ValueError('Escribe por qué no hay pago ese mes')
            con.execute('INSERT OR REPLACE INTO obligatorios_omitidos(obligatorio_id,periodo,nota,'
                        'usuario_id,creado) VALUES(?,?,?,?,?)',
                        (oid, periodo, _norm(nota)[:300], usuario_id,
                         ahora_cl().isoformat(timespec='seconds')))
        con.commit()
    finally:
        con.close()


def compra_de_foto(nombre):
    """Id de la compra que tiene adjunto ese archivo, o None. Sirve para no servirle al
    rol inventario la foto de una liquidación de sueldo pidiéndola por su nombre."""
    con = _conn()
    try:
        r = con.execute('SELECT id FROM compras WHERE foto_path=? LIMIT 1', (nombre,)).fetchone()
        return r['id'] if r else None
    finally:
        con.close()


def inicio_registro():
    """Primera fecha con gastos registrados, por ámbito: {'operacion': 'YYYY-MM-DD',
    'administracion': ...}. Sirve para no comparar contra un período en que ese tipo de
    gasto todavía no se anotaba: los sueldos e impuestos se registran recién desde 2025,
    y comparar contra 2024 mostraría un alza que no existe."""
    con = _conn()
    try:
        filas = con.execute(
            "SELECT COALESCE(cat.ambito,'sin_categoria') AS a, MIN(c.fecha) AS f "
            "FROM compras c LEFT JOIN categorias cat ON cat.id=c.categoria_id "
            "GROUP BY a").fetchall()
        return {r['a']: r['f'] for r in filas}
    finally:
        con.close()


def filas_export(desde=None, hasta=None):
    """Filas planas (una por ítem de compra) para exportar a Excel."""
    con = _conn()
    try:
        cond, vals = [], []
        if desde:
            cond.append('c.fecha>=?'); vals.append(desde)
        if hasta:
            cond.append('c.fecha<=?'); vals.append(hasta)
        where = (' WHERE ' + ' AND '.join(cond)) if cond else ''
        filas = _rows(con.execute(
            f"SELECT c.fecha, pr.nombre AS proveedor, c.tipo_doc, c.nro_doc, "
            f"c.forma_pago, c.tipo_gasto, cat.nombre AS categoria, "
            f"p.nombre AS producto, i.marca, i.cantidad, i.precio_unitario, i.subtotal, "
            f"c.moneda, c.tipo_cambio, c.costo_despacho, c.costo_importacion, c.total, c.total_clp, "
            f"COALESCE(c.naturaleza,'gasto') AS naturaleza "
            f"FROM compras c JOIN compra_items i ON i.compra_id=c.id "
            f"LEFT JOIN proveedores pr ON pr.id=c.proveedor_id "
            f"LEFT JOIN categorias cat ON cat.id=c.categoria_id "
            f"LEFT JOIN productos p ON p.id=i.producto_id{where} "
            f"ORDER BY c.fecha DESC, c.id DESC", vals))
        for f in filas:
            f['forma_pago'] = FORMAS_PAGO_LABEL.get(f['forma_pago'], f['forma_pago'])
        return filas
    finally:
        con.close()
