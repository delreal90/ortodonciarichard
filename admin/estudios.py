"""
estudios.py — Los estudios de ortodoncia de DentiDesk (ficha "Examen odontológico →
Ortodoncia") guardados en clinica.db para el buscador de casos.

Cómo llegan (verificado en vivo el 2026-12-10): DentiDesk tiene dos consultas
internas, con la sesión del navegador:
    ajax/ajaxFichaEspecial.php?accion=get_historial_ortodoncia&id_ficha_medica=F
        -> [{id_ortodoncia, fecha_creacion_ortodoncia}]
    ajax/ajaxFichaEspecial.php?accion=get_ortodoncia&id_ortodoncia=O&id_ficha_medica=F
        -> {165 campos en MAYÚSCULAS}
`id_ficha_medica` NO es el id de paciente: solo aparece dentro de ficha.php (~940 KB,
medio segundo). La extensión F2 lo lee una vez y el backend lo recuerda.
El login de DentiDesk tiene captcha, así que esto lo hace la extensión, nunca Render.

Por qué SQLite y no jsonstore (excepción a la regla 2, mismo criterio que kpi.py):
~3.000 pacientes × 165 campos son decenas de MB; un JSON se parsea entero en cada
guardado y Render tiene 512 MB. Las tablas `estudios_orto` y `estudios_pacientes`
NO están en clinico.TABLAS_PROYECTADAS: no se reconstruyen de ninguna parte sin
volver a leer DentiDesk. backup.py ya respalda clinica.db.

⚠️ Dato clínico: nunca al log, nunca al repo.

Interpretación (decisiones del Dr. Alberto, 2026-12-10):
  · Una clase de Angle con dos valores, "I --- II 1/2", es OC --- RC (oclusión
    céntrica, relación céntrica). Para clasificar manda la RC.
  · En muchos estudios las listas (tipo esqueletal, biotipo) quedan sin elegir y lo
    que manda es el TEXTO del diagnóstico. Si la lista está vacía se saca del texto,
    y cada dato guarda su `origen` ('lista' | 'texto').
"""

import json
import logging
import re

import basedatos
import fechas
from texto import sin_tildes

log = logging.getLogger(__name__)

ESQUELETAL = {'1': ('I', 'Tipo I'), '2': ('II', 'Tipo II Mandíbula'),
              '3': ('II', 'Tipo II Maxilar'), '4': ('III', 'Tipo III Mandíbula'),
              '5': ('III', 'Tipo III Maxilar')}
BIOTIPO = {'1': 'mesofacial', '2': 'braquifacial', '3': 'dolicofacial'}

# Campos de texto que entran a la búsqueda por palabras.
CAMPOS_TEXTO = ('RESUMEN_DIAGNOSTICO', 'RESUMEN_PLAN_TRATAMIENTO', 'RESUMEN_PRONOSTICO',
                'RESUMEN_APARATOS', 'DIAGNOSTICO_CEFALOMETRICO', 'PROBLEMAS_ANALISIS_MODELO',
                'PROBLEMAS_PATOLOGICOS', 'PROBLEMAS_DESA_HABITOS', 'PROBLEMAS_DESA_VERTICAL',
                'PROBLEMAS_DESA_TRANSVERSAL', 'PROBLEMAS_DESA_SAGITAL',
                'PROBLEMAS_DESA_INTRAARCOS', 'EXAMEN_FUNCIONAL_PROBLEMAS', 'OTROS_TXT')

# Un paciente ya revisado se vuelve a leer si tuvo una cita de estudio o de inicio
# después de la revisión (ahí nace o se completa un estudio), o cada tanto igual.
REVISAR_CADA_DIAS = 180
LOTE_MAX = 60

_TABLAS = """
CREATE TABLE IF NOT EXISTS estudios_orto (
    id_ortodoncia     TEXT PRIMARY KEY,
    rut               TEXT NOT NULL,
    id_paciente       TEXT,
    id_ficha_medica   TEXT,
    fecha             TEXT,      -- creación del estudio (YYYY-MM-DD)
    actualizado       TEXT,
    id_usuario        TEXT,
    esqueletal        TEXT,      -- I | II | III | ''
    esqueletal_det    TEXT,
    esqueletal_origen TEXT,      -- lista | texto | ''
    biotipo           TEXT,      -- mesofacial | braquifacial | dolicofacial | ''
    biotipo_origen    TEXT,
    molar_der         TEXT,      -- clase usada (RC si hay, si no OC): I | II | III | ''
    molar_izq         TEXT,
    canina_der        TEXT,
    canina_izq        TEXT,
    clases_origen     TEXT,      -- lista | texto | ''
    clases_json       TEXT,      -- detalle OC/RC por sitio y lado
    resalte           REAL,
    sobremordida      REAL,
    anb               REAL,
    texto             TEXT,      -- diagnóstico + plan + aparatos... sin tildes, minúsculas
    campos            TEXT,      -- JSON crudo de DentiDesk
    recibido          TEXT
);
CREATE TABLE IF NOT EXISTS estudios_pacientes (
    rut             TEXT PRIMARY KEY,
    id_paciente     TEXT,
    id_ficha_medica TEXT,
    revisado        TEXT,
    n_estudios      INTEGER
);
"""
_INDICES = """
CREATE INDEX IF NOT EXISTS ix_eo_rut ON estudios_orto(rut);
"""
_COLS = ('id_ortodoncia', 'rut', 'id_paciente', 'id_ficha_medica', 'fecha', 'actualizado',
         'id_usuario', 'esqueletal', 'esqueletal_det', 'esqueletal_origen', 'biotipo',
         'biotipo_origen', 'molar_der', 'molar_izq', 'canina_der', 'canina_izq',
         'clases_origen', 'clases_json', 'resalte', 'sobremordida', 'anb', 'texto',
         'campos', 'recibido')


def init_db():
    con = basedatos.conectar()
    try:
        con.executescript(_TABLAS)
        con.executescript(_INDICES)
        con.commit()
    finally:
        con.close()


# ── Interpretación ───────────────────────────────────────────────────────────

_RE_CLASE = re.compile(r'\b(iii|ii|i)\b(?:\s*(?:div(?:ision)?\.?\s*[12])?\s*(\d)\s*/\s*4|\s*(1)\s*/\s*2)?')
_RE_SEP = re.compile(r'\s*(?:-{2,}|—|–)\s*')


def clase(txt):
    """'II 1/2' -> {'clase': 'II', 'cuartos': 2}. Cuartos de cúspide de desviación
    desde Clase I; Clase II o III sin fracción = cúspide completa (4). None si no
    se entiende."""
    t = sin_tildes(txt or '').lower().replace('clase', ' ').strip()
    if not t:
        return None
    m = _RE_CLASE.search(t)
    if not m:
        return None
    c = m.group(1).upper()
    if c == 'I':
        return {'clase': 'I', 'cuartos': 0}
    if m.group(2):
        q = int(m.group(2))
    elif m.group(3):
        q = 2
    else:
        q = 4
    return {'clase': c, 'cuartos': q}


def oc_rc(txt):
    """'I --- II 1/2' -> (OC, RC). Un solo valor = el mismo en OC y RC no se sabe:
    se devuelve como OC y RC None."""
    partes = [p for p in _RE_SEP.split(txt or '') if p.strip()]
    if not partes:
        return None, None
    oc = clase(partes[0])
    rc = clase(partes[1]) if len(partes) > 1 else None
    return oc, rc


def _clase_usada(*valores):
    """La primera clase con sentido: RC del análisis de modelos, OC, examen clínico."""
    for v in valores:
        if v and v.get('clase'):
            return v['clase']
    return ''


_RE_TXT_MOLAR = re.compile(r'clase\s+molar\s*(?:derecha|der\.?|izquierda|izq\.?)?\s*:?\s*([iv]+(?:\s*\d\s*/\s*\d)?)')
_RE_TXT_CANINA = re.compile(r'clase\s+canina\s*:?\s*([iv]+(?:\s*\d\s*/\s*\d)?)')
_RE_TXT_ESQ = [re.compile(r'clase\s+(iii|ii|i)\s+esquel'),
               re.compile(r'esqueletal\s*(?:clase|tipo)?\s*:?\s*(iii|ii|i)\b'),
               re.compile(r'\btipo\s+(iii|ii|i)\s+esquel')]
_BIOTIPOS_TXT = (('dolico', 'dolicofacial'), ('braqui', 'braquifacial'), ('meso', 'mesofacial'))


def _num(v):
    try:
        return float(str(v).replace(',', '.'))
    except (TypeError, ValueError):
        return None


def interpretar(campos):
    """De los 165 campos crudos a las columnas que se filtran."""
    g = lambda k: (campos.get(k) or '').strip() if isinstance(campos.get(k), str) else campos.get(k)
    texto = ' \n'.join(str(g(k)) for k in CAMPOS_TEXTO if g(k))
    t = sin_tildes(texto).lower()

    esq, esq_det, esq_origen = '', '', ''
    cod = str(g('DIAG_ESQUELETAL') or '0')
    if cod in ESQUELETAL:
        (esq, esq_det), esq_origen = ESQUELETAL[cod], 'lista'
    else:
        for rx in _RE_TXT_ESQ:
            m = rx.search(t)
            if m:
                esq, esq_det, esq_origen = m.group(1).upper(), '', 'texto'
                break

    bio, bio_origen = '', ''
    cod = str(g('DIAG_FACIAL') or g('EXTRAORAL_CARA') or '0')
    if cod in BIOTIPO:
        bio, bio_origen = BIOTIPO[cod], 'lista'
    else:
        for raiz, nombre in _BIOTIPOS_TXT:
            if raiz in t:
                bio, bio_origen = nombre, 'texto'
                break

    detalle = {}
    for sitio, lado, k_angle, k_clin in (
            ('molar', 'der', 'MOLAR_DERECHA_ANGLE', 'MOLAR_PERM_DERECHO'),
            ('molar', 'izq', 'MOLAR_IZQUIERDA_ANGLE', 'MOLAR_PERM_IZQUIERDO'),
            ('canina', 'der', 'CANINA_DERECHA_ANGLE', 'CANINA_DERECHA'),
            ('canina', 'izq', 'CANINA_IZQUIERDA_ANGLE', 'CANINA_IZQUIERDA')):
        oc, rc = oc_rc(g(k_angle))
        clin = clase(g(k_clin))
        detalle['%s_%s' % (sitio, lado)] = {'oc': oc, 'rc': rc, 'clinico': clin,
                                             'crudo': g(k_angle) or g(k_clin) or ''}
    usadas = {k: _clase_usada(v['rc'], v['oc'], v['clinico']) for k, v in detalle.items()}
    origen = 'lista' if any(usadas.values()) else ''
    if not any(usadas.values()):
        m, c = _RE_TXT_MOLAR.search(t), _RE_TXT_CANINA.search(t)
        cm = clase(m.group(1)) if m else None
        cc = clase(c.group(1)) if c else None
        if cm or cc:
            origen = 'texto'
            usadas = {'molar_der': cm['clase'] if cm else '', 'molar_izq': cm['clase'] if cm else '',
                      'canina_der': cc['clase'] if cc else '', 'canina_izq': cc['clase'] if cc else ''}

    return {
        'esqueletal': esq, 'esqueletal_det': esq_det, 'esqueletal_origen': esq_origen,
        'biotipo': bio, 'biotipo_origen': bio_origen,
        'molar_der': usadas['molar_der'], 'molar_izq': usadas['molar_izq'],
        'canina_der': usadas['canina_der'], 'canina_izq': usadas['canina_izq'],
        'clases_origen': origen, 'clases_json': json.dumps(detalle, ensure_ascii=False),
        'resalte': _num(g('SAGITAL_OJ')), 'sobremordida': _num(g('VERTICAL_OB')),
        'anb': _num(g('ANB_VALOR_T1')),
        'texto': t,
    }


# ── Recepción del lote ───────────────────────────────────────────────────────

def _limpiar_rut(rut):
    from scheduling import limpiar_rut
    return limpiar_rut(rut or '')


def recibir_lote(pacientes_lote):
    """`pacientes_lote` = [{rut, id_paciente, id_ficha_medica, estudios: [campos]}].
    La lista de estudios de cada paciente es COMPLETA: lo que ya no está en DentiDesk
    se borra. Devuelve conteos."""
    init_db()
    ahora = fechas.ahora_chile().isoformat(timespec='seconds')
    n_pac = n_est = rechazados = 0
    con = basedatos.conectar()
    try:
        con.execute('BEGIN')
        for p in (pacientes_lote or [])[:LOTE_MAX]:
            rut = _limpiar_rut(p.get('rut'))
            id_pac = str(p.get('id_paciente') or '').strip()
            fm = str(p.get('id_ficha_medica') or '').strip()
            if not rut or not id_pac.isdigit() or not (fm.isdigit() or fm == ''):
                rechazados += 1
                continue
            ids = []
            for c in p.get('estudios') or []:
                if not isinstance(c, dict):
                    continue
                ido = str(c.get('ID_ORTODONCIA') or '').strip()
                # Un estudio de otra ficha médica no es de este paciente: se descarta.
                if not ido.isdigit() or str(c.get('ID_FICHA_MEDICA') or '') != fm:
                    rechazados += 1
                    continue
                d = interpretar(c)
                fila = {'id_ortodoncia': ido, 'rut': rut, 'id_paciente': id_pac,
                        'id_ficha_medica': fm,
                        'fecha': str(c.get('FECHA_CREACION_ORTODONCIA') or '')[:10],
                        'actualizado': str(c.get('FECHA_ACTUALIZACION_ORTODONCIA') or ''),
                        'id_usuario': str(c.get('ID_USUARIO') or ''),
                        'campos': json.dumps(c, ensure_ascii=False), 'recibido': ahora, **d}
                con.execute('INSERT OR REPLACE INTO estudios_orto (%s) VALUES (%s)' % (
                    ','.join(_COLS), ','.join('?' * len(_COLS))), [fila[k] for k in _COLS])
                ids.append(ido)
                n_est += 1
            if ids:
                con.execute('DELETE FROM estudios_orto WHERE rut = ? AND id_ortodoncia NOT IN (%s)'
                            % ','.join('?' * len(ids)), [rut] + ids)
            else:
                con.execute('DELETE FROM estudios_orto WHERE rut = ?', (rut,))
            con.execute('INSERT OR REPLACE INTO estudios_pacientes (rut, id_paciente, '
                        'id_ficha_medica, revisado, n_estudios) VALUES (?,?,?,?,?)',
                        (rut, id_pac, fm, ahora, len(ids)))
            n_pac += 1
        # Que el buscador de casos se rearme en la próxima búsqueda con lo nuevo.
        con.execute('CREATE TABLE IF NOT EXISTS meta (clave TEXT PRIMARY KEY, valor TEXT)')
        con.execute("DELETE FROM meta WHERE clave = 'casos_proyeccion'")
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()
    return {'pacientes': n_pac, 'estudios': n_est, 'rechazados': rechazados}


# ── Qué leer ─────────────────────────────────────────────────────────────────

def pendientes(limite=25, hoy=None):
    """Pacientes de ortodoncia que la extensión debe leer, el más urgente primero:
    nunca revisados (por su cita de estudio/inicio más reciente), y después los que
    tuvieron una cita de estudio o inicio desde su última revisión o hace más de
    REVISAR_CADA_DIAS que no se revisan. Solo los que tienen id de paciente."""
    import kpi
    import pacientes as _pac
    from datetime import timedelta
    init_db()
    kpi.init_db()
    hoy = hoy or fechas.hoy_chile()
    idx = _pac._load_index()
    con = basedatos.conectar()
    try:
        ultima = dict(con.execute(
            "SELECT rut, MAX(fecha) FROM citas WHERE rut != '' AND doctor IN "
            "('alberto','rodrigo','octavio') AND categoria IN "
            "('estudio','inicio_fijos','inicio_alineadores') AND fecha <= ? GROUP BY rut",
            (hoy.isoformat(),)).fetchall())
        revisados = {r[0]: (r[1], r[2]) for r in con.execute(
            'SELECT rut, revisado, id_ficha_medica FROM estudios_pacientes')}
    finally:
        con.close()
    vencido = (hoy - timedelta(days=REVISAR_CADA_DIAS)).isoformat()
    nuevos, otra_vez = [], []
    for rut, f in ultima.items():
        id_pac = str((idx.get(rut) or {}).get('id_paciente') or '')
        if not id_pac.isdigit():
            continue
        item = {'rut': rut, 'id_paciente': id_pac, 'id_ficha_medica': '', 'orden': f}
        if rut not in revisados:
            nuevos.append(item)
            continue
        rev, fm = revisados[rut]
        item['id_ficha_medica'] = fm or ''
        if f > (rev or '')[:10] or (rev or '') < vencido:
            otra_vez.append(item)
    nuevos.sort(key=lambda x: x['orden'], reverse=True)
    otra_vez.sort(key=lambda x: x['orden'], reverse=True)
    lista = (nuevos + otra_vez)[:max(1, min(int(limite), LOTE_MAX))]
    for x in lista:
        x.pop('orden', None)
    return {'pendientes': lista, 'faltan': len(nuevos) + len(otra_vez),
            'nunca_revisados': len(nuevos)}


def estado():
    init_db()
    con = basedatos.conectar()
    try:
        n_pac, con_est = con.execute(
            'SELECT COUNT(*), SUM(n_estudios > 0) FROM estudios_pacientes').fetchone()
        n_est = con.execute('SELECT COUNT(*) FROM estudios_orto').fetchone()[0]
        ult = con.execute('SELECT MAX(revisado) FROM estudios_pacientes').fetchone()[0]
        origen = dict(con.execute(
            "SELECT esqueletal_origen, COUNT(*) FROM estudios_orto GROUP BY 1").fetchall())
    finally:
        con.close()
    return {'pacientes_revisados': n_pac or 0, 'con_estudio': con_est or 0,
            'estudios': n_est, 'ultima_lectura': ult, 'esqueletal_origen': origen}


def de_paciente(rut):
    """Los estudios de un paciente, para la línea de tiempo del buscador."""
    init_db()
    con = basedatos.conectar()
    try:
        filas = con.execute(
            'SELECT id_ortodoncia, fecha, esqueletal, esqueletal_det, esqueletal_origen, '
            'biotipo, biotipo_origen, molar_der, molar_izq, canina_der, canina_izq, '
            'clases_origen, clases_json, resalte, sobremordida, anb, campos '
            'FROM estudios_orto WHERE rut = ? ORDER BY fecha', (rut,)).fetchall()
    finally:
        con.close()
    out = []
    for f in filas:
        c = json.loads(f[16] or '{}')
        out.append({'id': f[0], 'fecha': f[1], 'esqueletal': f[2], 'esqueletal_det': f[3],
                    'esqueletal_origen': f[4], 'biotipo': f[5], 'biotipo_origen': f[6],
                    'molar_der': f[7], 'molar_izq': f[8], 'canina_der': f[9],
                    'canina_izq': f[10], 'clases_origen': f[11],
                    'clases': json.loads(f[12] or '{}'), 'resalte': f[13],
                    'sobremordida': f[14], 'anb': f[15],
                    'diagnostico': c.get('RESUMEN_DIAGNOSTICO') or '',
                    'plan': c.get('RESUMEN_PLAN_TRATAMIENTO') or '',
                    'pronostico': c.get('RESUMEN_PRONOSTICO') or '',
                    'aparatos': c.get('RESUMEN_APARATOS') or ''})
    return out


def todos_por_rut():
    """{rut: [(fecha, fila dict)]} con lo que el buscador une a cada tratamiento."""
    init_db()
    con = basedatos.conectar()
    try:
        filas = con.execute(
            'SELECT rut, id_ortodoncia, fecha, esqueletal, biotipo, molar_der, molar_izq, '
            'canina_der, canina_izq, anb, resalte FROM estudios_orto WHERE fecha != "" '
            'ORDER BY rut, fecha').fetchall()
    finally:
        con.close()
    out = {}
    for r in filas:
        out.setdefault(r[0], []).append({
            'id': r[1], 'fecha': r[2], 'esqueletal': r[3] or '', 'biotipo': r[4] or '',
            'molar_der': r[5] or '', 'molar_izq': r[6] or '', 'canina_der': r[7] or '',
            'canina_izq': r[8] or '', 'anb': r[9], 'resalte': r[10]})
    return out
