"""
casos.py — Buscador de casos tratados: cada tratamiento armado desde la agenda.

Pedido del Dr. Alberto (2026-11-24): buscar pacientes por características del
paciente y del tratamiento —doctor, aparato usado (p. ej. un distalizador tipo
Carriere), edad al inicio, primera o segunda fase— y ver tiempos de tratamiento.
Es la base de lo que viene después: mostrarle a un paciente casos como el suyo.

De dónde sale: SOLO de la tabla `citas` de clinica.db (5 años de agenda) y de la
tabla `pacientes` (fecha de nacimiento y sexo). Cero red. Las evoluciones de
DentiDesk todavía NO están en la base (fase 2 del plan).

Qué es un "episodio": un tramo de tratamiento de ortodoncia, desde que se instala
un aparato hasta que se retira (o hasta que el paciente deja de venir). Lo arma
`armar_episodios()` recorriendo las citas que ocurrieron de un paciente, en orden.

⚠️ Cosas que NO se pueden saber desde la agenda, y que el buscador declara en vez
de esconder:
  · El inicio de quien ya estaba en tratamiento antes de 2021 (la base parte ahí).
    Esos episodios se marcan `inicio_confiable=0` y NO entran a los promedios.
  · El motivo de una cita es el nombre que alguien escribió en DentiDesk: el ~17 %
    de las citas no trae motivo. Un aparato instalado en una cita sin motivo no se ve.
  · "Fase 2" es una REGLA (ver `_fase`), no un dato que alguien haya marcado.

Proyección: tablas `episodios` y `episodio_aparatos`, que este módulo es dueño de
borrar y rehacer (`proyectar()`). Se rehace en la proyección nocturna de
clinico.proyectar_todo() y, si quedó vieja, al consultar.
"""

import json
import logging
import statistics
from datetime import date, datetime, timedelta

import basedatos
import fechas
import kpi
from control_dental import _normalizar
from texto import sin_tildes

log = logging.getLogger(__name__)


# ── Diccionario de motivos ───────────────────────────────────────────────────
# Cada motivo (normalizado: sin tildes, minúsculas) dice QUÉ pasó en la cita.
# Son listas propias y no las de kpi/control_dental a propósito: esas responden
# "¿inició?" o "¿hay que mandarle el correo?", y acá la pregunta es otra —qué
# aparato y si cierra el tratamiento—. Ej.: 'retenedor fijo' es INICIO para el
# embudo comercial pero acá es el FIN (contención).

# Familias de aparatos, con el nombre que ve el doctor en el panel.
FAMILIAS = {
    'brackets':      'Brackets (fijos)',
    'alineadores':   'Alineadores',
    'distalizador':  'Distalizador (Carriere, Distal Jet, Péndulo)',
    'expansor':      'Expansor (disyuntor, Hyrax, MARPE, quad helix)',
    'clase2_funcional': 'Clase II funcional (Forsus, Herbst)',
    'clase3':        'Clase III (máscara de Laire)',
    'barra_nance':   'Barra palatina / lingual / Nance',
    'placa':         'Placa removible',
    'dos_por_cuatro': '2 x 4',
    'microtornillos': 'Microtornillos',
    'reinicio':      'Reinicio de tratamiento',
}

# Familias que hacen de un episodio un tratamiento INTEGRAL (el resto, solas,
# son tratamiento interceptivo / de primera fase).
FAMILIAS_INTEGRALES = {'brackets', 'alineadores'}

_INSTALACION = {
    # brackets
    'montaje total': 'brackets', 'montaje parcial': 'brackets',
    'montaje lingual parcial': 'brackets', 'montaje lingual total': 'brackets',
    'montaje vestibular + digitrack': 'brackets',
    'montaje lingual + digitrack': 'brackets',
    # alineadores
    'instalar digitrack': 'alineadores', 'instalar invisalign': 'alineadores',
    'instalar clear correct': 'alineadores',
    'explicacion plan + instalacion digitrack': 'alineadores',
    # distalizadores
    'instalar carriere': 'distalizador', 'instalar distal jet': 'distalizador',
    'instalar pendulo': 'distalizador',
    # expansores
    'disyuntor': 'expansor', 'instalar hyrax': 'expansor',
    'cementar marpe (expansor)': 'expansor', 'quad helix': 'expansor',
    'explicacion plan + disyuntor': 'expansor',
    # clase II funcional
    'instalar forsus': 'clase2_funcional', 'instalar apto. herbst': 'clase2_funcional',
    # clase III
    'mascara de laire': 'clase3', 'de laire esqueletal': 'clase3',
    # anclaje
    'barra palatina / hg': 'barra_nance', 'barra lingual': 'barra_nance',
    'nance': 'barra_nance', 'bandas': 'barra_nance', 'bandas + higiene': 'barra_nance',
    # removibles y otros
    'placa': 'placa',
    'instalar 2 x 4': 'dos_por_cuatro',
    'reinicio': 'reinicio',
}

# Pasos previos a instalar (impresiones, separaciones): el tratamiento empieza ahí
# si la instalación viene dentro de `_PREP_MAX_DIAS`. Solos no abren nada.
_PREPARACION = {
    'separaciones': None,
    'scanner p / carriere': 'distalizador',
    'scanner digitrack': 'alineadores', 'impresion p / invisalign': 'alineadores',
    'impresion + bandas p / pendulo': 'distalizador',
    'impresion + bandas p / distal jet': 'distalizador',
    'impresion p / disyuntor': 'expansor',
    'impresion + bandas p / disyuntor': 'expansor',
    'impresion + sep. p / hyrax': 'expansor',
    'impresion + bandas p / qh': 'expansor',
    'impresion + bandas p / de laire esqueletal': 'clase3',
    'impresion + bandas p / barra': 'barra_nance',
    'impresion + bandas p / nance': 'barra_nance',
    'impresion arrastre + bandas': 'barra_nance',
    'impresion p / placa': 'placa',
    'explicacion plan + separaciones': None,
}

# Cierran el tratamiento completo.
_RETIRO_TOTAL = {
    'retiro total', 'retiro digitrack', 'retiro invisalign', 'retiro clear correct',
    'retiro total + inicio', 'retiro aptos. por alergia',
}

# Retiran UN aparato. Cierran el episodio solo si no hay brackets ni alineadores.
_RETIRO_FASE = {
    'retiro parcial', 'retiro 2 x 4', 'retiro disyuntor', 'retiro forsus',
    'retiro pendulo', 'retiro mascara de laire', 'retiro barra palatina',
}

# Contención: si aparece sin un retiro antes, igual marca el fin.
_CONTENCION = {
    'retenedor fijo', 'control contencion', 'control pasivo',
    'retiro retenedores fijos', 'impresion p / essix',
    'impresion p / retenedor fijo', 'imp essix + scanner final + fotos + rx',
    'impresion p / essix + rx + scanner final',
}

# Ortodoncia que no es tratamiento activo (bruxismo, otra especialidad).
# Pasos de un tratamiento ya en marcha: cuentan como control y NUNCA abren un
# episodio (un refinamiento o una cadeneta no son el inicio de nada).
_EN_TRATAMIENTO = {
    'instalar refinamiento digitrack', 'scanner refinamiento digitrack',
    'gomas / cadenetas', 'retiro arco', 'reubicar brackets', 'pegar tubos',
    'attatchments', 'instalar arco',
}

# Accesorios: suman su familia al episodio abierto, pero solos no abren uno.
_ACCESORIOS = {'instalar microtornillos': 'microtornillos'}

_IGNORAR = {'control plano relajacion', 'plano relajacion', 'control / evaluacion pv'}

# Doctores de ortodoncia: los episodios se arman solo con sus citas. El Dr. Vial
# (rehabilitación) y radiología no cuentan.
DOCTORES_ORTO = ('alberto', 'rodrigo', 'octavio')

# Reglas del armado. Constantes con nombre para que se puedan discutir.
_PREP_MAX_DIAS = 60           # preparación → instalación
PAUSA_MAX_DIAS = 270          # 9 meses sin venir = el episodio quedó sin cierre
_PLACA_ES_CONTENCION_DIAS = 365   # una placa dentro del año de un retiro es contención
_PREVIO_CONTROLES_DIAS = 120  # controles en este lapso antes del "inicio" = ya estaba en tratamiento
INICIO_BASE = '2021-01-04'    # primera fecha de la agenda guardada
_CONFIABLE_DESDE = '2021-02-01'   # un "inicio" en el primer mes puede ser el corte de la base
MIN_CASOS = 5                 # bajo esto no se informa promedio ni mediana


def tipo_cita(motivo, categoria=''):
    """('instalacion'|'preparacion'|'retiro_total'|'retiro_fase'|'contencion'|
    'control'|'urgencia'|'otro'|'ignorar', familia o None)."""
    clave = _normalizar(motivo)
    if not clave:
        return 'sin_motivo', None
    if clave in _IGNORAR:
        return 'ignorar', None
    if clave in _INSTALACION:
        return 'instalacion', _INSTALACION[clave]
    if clave in _PREPARACION:
        return 'preparacion', _PREPARACION[clave]
    if clave in _RETIRO_TOTAL:
        return 'retiro_total', None
    if clave in _RETIRO_FASE:
        return 'retiro_fase', None
    if clave in _EN_TRATAMIENTO:
        return 'control', None
    if clave in _ACCESORIOS:
        return 'accesorio', _ACCESORIOS[clave]
    if clave in _CONTENCION:
        return 'contencion', None
    if categoria == 'urgencia' or clave in kpi._URGENCIA:
        return 'urgencia', None
    if categoria == 'control':
        return 'control', None
    return 'otro', None


def _d(iso):
    return date.fromisoformat(iso[:10])


def _meses(desde, hasta):
    return round((_d(hasta) - _d(desde)).days / 30.44, 1)


def _edad(nacimiento, a_fecha):
    if not nacimiento:
        return None
    try:
        n = _d(nacimiento)
    except ValueError:
        return None
    f = _d(a_fecha)
    anios = f.year - n.year - ((f.month, f.day) < (n.month, n.day))
    return anios if 0 <= anios < 110 else None


# ── El armado ────────────────────────────────────────────────────────────────

def armar_episodios(citas, hoy=None):
    """Recibe las citas QUE OCURRIERON de UN paciente (dicts con fecha, motivo,
    categoria, doctor), en cualquier orden. Devuelve la lista de episodios.

    Reglas, en orden:
      · Un episodio se abre con una INSTALACIÓN. Si hubo una preparación (impresión,
        separaciones) en los `_PREP_MAX_DIAS` previos, el inicio es esa fecha.
      · Se cierra con un RETIRO TOTAL o con la primera cita de CONTENCIÓN → `terminado`.
      · Un RETIRO DE FASE (disyuntor, 2x4…) lo cierra solo si el episodio no tiene
        brackets ni alineadores → `fase_terminada`.
      · Si pasan `PAUSA_MAX_DIAS` sin ninguna cita, se cierra en la última → `sin_cierre`.
      · Lo que sigue abierto al final es `en_curso` (o `sin_cierre` si hace mucho).
    """
    hoy = hoy or fechas.hoy_chile()
    citas = sorted(citas, key=lambda c: (c['fecha'], c.get('hora') or ''))
    episodios = []
    ep = None
    prep = None              # (fecha, familia) de la última preparación sin abrir
    ultimo_fin = None        # fecha del último cierre (para la placa de contención)
    ult_actividad = None     # última cita de tratamiento, dentro o fuera de episodio

    def cerrar(estado, fecha_fin):
        nonlocal ep, ultimo_fin
        ep['estado'] = estado
        ep['fin'] = fecha_fin
        episodios.append(ep)
        ultimo_fin = fecha_fin
        ep = None

    for c in citas:
        tipo, fam = tipo_cita(c.get('motivo'), c.get('categoria'))
        if tipo == 'ignorar':
            continue
        f = c['fecha'][:10]

        # La placa dentro del año siguiente a un cierre es la contención.
        if tipo == 'instalacion' and fam == 'placa' and ultimo_fin and \
                (_d(f) - _d(ultimo_fin)).days <= _PLACA_ES_CONTENCION_DIAS and ep is None:
            tipo, fam = 'contencion', None

        if ep is not None and (_d(f) - _d(ep['ultima'])).days > PAUSA_MAX_DIAS:
            cerrar('sin_cierre', ep['ultima'])

        if ep is None:
            if tipo == 'preparacion':
                prep = (f, fam)
            elif tipo == 'instalacion':
                inicio = f
                if prep and (_d(f) - _d(prep[0])).days <= _PREP_MAX_DIAS:
                    inicio = prep[0]
                # Solo importa antes del PRIMER episodio: es el paciente que ya
                # venía en tratamiento cuando parte la base (o antes del sistema).
                previo = not episodios and ult_actividad and \
                    (_d(inicio) - _d(ult_actividad)).days <= _PREVIO_CONTROLES_DIAS
                ep = {'inicio': inicio, 'ultima': f, 'aparatos': [],
                      'citas': [], 'n_controles': 0, 'n_urgencias': 0,
                      'inicio_confiable': not previo and inicio >= _CONFIABLE_DESDE,
                      'doctores': {}}
                if prep and prep[1] and inicio == prep[0]:
                    ep['aparatos'].append({'familia': prep[1], 'motivo': '', 'fecha': prep[0]})
                prep = None
            if tipo in ('control', 'urgencia', 'retiro_fase', 'contencion',
                        'retiro_total'):
                ult_actividad = f
            if ep is None:
                continue

        # Dentro de un episodio.
        ep['ultima'] = f
        ult_actividad = f
        ep['citas'].append(f)
        doc = c.get('doctor') or ''
        if doc:
            ep['doctores'][doc] = ep['doctores'].get(doc, 0) + 1
        if tipo in ('instalacion', 'preparacion', 'accesorio') and fam:
            ep['aparatos'].append({'familia': fam, 'motivo': c.get('motivo') or '',
                                   'fecha': f})
        elif tipo == 'control':
            ep['n_controles'] += 1
        elif tipo == 'urgencia':
            ep['n_urgencias'] += 1
        elif tipo in ('retiro_total', 'contencion'):
            cerrar('terminado', f)
        elif tipo == 'retiro_fase':
            familias = {a['familia'] for a in ep['aparatos']}
            if not familias & FAMILIAS_INTEGRALES:
                cerrar('fase_terminada', f)

    if ep is not None:
        if (hoy - _d(ep['ultima'])).days > PAUSA_MAX_DIAS:
            cerrar('sin_cierre', ep['ultima'])
        else:
            ep['estado'] = 'en_curso'
            ep['fin'] = None
            episodios.append(ep)

    # Fase y tipo, ya con la historia completa del paciente.
    previo_interceptivo = False
    previo_integral = False
    for n, e in enumerate(episodios, 1):
        familias = []
        for a in e['aparatos']:
            if a['familia'] not in familias:
                familias.append(a['familia'])
        e['familias'] = familias
        e['orden'] = n
        e['tipo'] = 'integral' if set(familias) & FAMILIAS_INTEGRALES else 'interceptivo'
        e['fase'] = _fase(e['tipo'], previo_interceptivo, previo_integral)
        if e['tipo'] == 'interceptivo':
            previo_interceptivo = True
        else:
            previo_integral = True
        e['doctor'] = max(e['doctores'], key=e['doctores'].get) if e['doctores'] else ''
        e['n_citas'] = len(e['citas'])
        fin_o_ultima = e['fin'] or e['ultima']
        e['meses'] = _meses(e['inicio'], fin_o_ultima)
    return episodios


def _fase(tipo, hubo_interceptivo, hubo_integral):
    """⚠️ Es una regla, no un dato: 'fase_1' = tratamiento interceptivo (sin brackets
    ni alineadores); 'fase_2' = tratamiento integral de alguien que antes tuvo uno
    interceptivo; 'unica' = integral sin interceptivo previo; 'retratamiento' =
    integral después de otro integral."""
    if tipo == 'interceptivo':
        return 'fase_1'
    if hubo_integral:
        return 'retratamiento'
    return 'fase_2' if hubo_interceptivo else 'unica'


# ── Proyección a clinica.db ──────────────────────────────────────────────────

_TABLAS = """
CREATE TABLE IF NOT EXISTS episodios (
    id               TEXT PRIMARY KEY,   -- rut:orden
    rut              TEXT NOT NULL,
    orden            INTEGER,
    tipo             TEXT,               -- integral | interceptivo
    fase             TEXT,               -- fase_1 | fase_2 | unica | retratamiento
    doctor           TEXT,
    inicio           TEXT,
    fin              TEXT,               -- NULL si sigue en curso
    ultima_cita      TEXT,
    estado           TEXT,               -- terminado | fase_terminada | sin_cierre | en_curso
    meses            REAL,               -- inicio → fin (o → última cita)
    edad_inicio      INTEGER,
    sexo             TEXT,
    familias         TEXT,               -- JSON
    n_citas          INTEGER,
    n_controles      INTEGER,
    n_urgencias      INTEGER,
    inicio_confiable INTEGER,
    id_estudio       TEXT,               -- estudio de ortodoncia unido (estudios.py)
    esqueletal       TEXT,
    biotipo          TEXT,
    molar_der        TEXT,
    molar_izq        TEXT,
    canina_der       TEXT,
    canina_izq       TEXT,
    anb              REAL
);
CREATE TABLE IF NOT EXISTS episodio_aparatos (
    episodio_id TEXT NOT NULL,
    familia     TEXT NOT NULL,
    motivo      TEXT,
    fecha       TEXT
);
"""
_INDICES = """
CREATE INDEX IF NOT EXISTS ix_epi_rut    ON episodios(rut);
CREATE INDEX IF NOT EXISTS ix_epi_doctor ON episodios(doctor);
CREATE INDEX IF NOT EXISTS ix_epa_ep     ON episodio_aparatos(episodio_id);
CREATE INDEX IF NOT EXISTS ix_epa_fam    ON episodio_aparatos(familia);
"""
_COLS = ('id', 'rut', 'orden', 'tipo', 'fase', 'doctor', 'inicio', 'fin', 'ultima_cita',
         'estado', 'meses', 'edad_inicio', 'sexo', 'familias', 'n_citas',
         'n_controles', 'n_urgencias', 'inicio_confiable', 'id_estudio', 'esqueletal',
         'biotipo', 'molar_der', 'molar_izq', 'canina_der', 'canina_izq', 'anb')
_COLS_ESTUDIO = ('id_estudio', 'esqueletal', 'biotipo', 'molar_der', 'molar_izq',
                 'canina_der', 'canina_izq', 'anb')

# Un estudio se une al tratamiento si es el último hecho antes del inicio, o hasta
# 60 días después (a veces se ingresa al explicar el plan, con el aparato ya puesto),
# y no tiene más de 3 años de antigüedad respecto del inicio.
_ESTUDIO_DESPUES_DIAS = 60
_ESTUDIO_ANTES_DIAS = 3 * 365


def init_db():
    con = basedatos.conectar()
    try:
        con.executescript(_TABLAS)
        # La tabla nacio sin las columnas del estudio (2026-12-10): se agregan.
        cols = {r[1] for r in con.execute('PRAGMA table_info(episodios)')}
        for c in _COLS_ESTUDIO:
            if c not in cols:
                con.execute('ALTER TABLE episodios ADD COLUMN %s %s'
                            % (c, 'REAL' if c == 'anb' else 'TEXT'))
        con.executescript(_INDICES)
        con.commit()
    finally:
        con.close()


def proyectar(hoy=None):
    """Rehace `episodios` y `episodio_aparatos` desde `citas`. Cero red."""
    hoy = hoy or fechas.hoy_chile()
    kpi.init_db()
    init_db()
    con = basedatos.conectar()
    try:
        filas = con.execute(
            "SELECT rut, fecha, hora, motivo, categoria, doctor FROM citas "
            "WHERE rut != '' AND doctor IN ({}) AND {} ORDER BY rut, fecha, hora".format(
                ','.join('?' * len(DOCTORES_ORTO)), kpi._SQL_OCURRIO),
            DOCTORES_ORTO).fetchall()
        try:
            pac = {r[0]: (r[1], r[2]) for r in con.execute(
                'SELECT rut, fecha_nacimiento, sexo FROM pacientes')}
        except Exception:
            pac = {}
    finally:
        con.close()

    por_rut = {}
    for r in filas:
        por_rut.setdefault(r[0], []).append(
            {'fecha': r[1], 'hora': r[2], 'motivo': r[3], 'categoria': r[4], 'doctor': r[5]})

    try:
        import estudios as _est
        est_por_rut = _est.todos_por_rut()
    except Exception as e:
        log.warning('[casos] no se pudieron leer los estudios: %r', e)
        est_por_rut = {}

    eps, aps = [], []
    for rut, citas in por_rut.items():
        nac, sexo = pac.get(rut, (None, None))
        for e in armar_episodios(citas, hoy):
            eid = '%s:%d' % (rut, e['orden'])
            eps.append((eid, rut, e['orden'], e['tipo'], e['fase'], e['doctor'],
                        e['inicio'], e['fin'], e['ultima'], e['estado'], e['meses'],
                        _edad(nac, e['inicio']), sexo or '',
                        json.dumps(e['familias']), e['n_citas'], e['n_controles'],
                        e['n_urgencias'], 1 if e['inicio_confiable'] else 0)
                       + _estudio_de(est_por_rut.get(rut), e['inicio']))
            for a in e['aparatos']:
                aps.append((eid, a['familia'], a['motivo'], a['fecha']))

    con = basedatos.conectar()
    try:
        con.execute('BEGIN')
        con.execute('DELETE FROM episodios')
        con.execute('DELETE FROM episodio_aparatos')
        con.executemany('INSERT INTO episodios (%s) VALUES (%s)' % (
            ','.join(_COLS), ','.join('?' * len(_COLS))), eps)
        con.executemany('INSERT INTO episodio_aparatos (episodio_id, familia, motivo, fecha)'
                        ' VALUES (?,?,?,?)', aps)
        con.execute("CREATE TABLE IF NOT EXISTS meta (clave TEXT PRIMARY KEY, valor TEXT)")
        con.execute("INSERT OR REPLACE INTO meta VALUES ('casos_proyeccion', ?)",
                    (fechas.ahora_chile().isoformat(timespec='seconds'),))
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()
    return {'ok': True, 'episodios': len(eps), 'pacientes': len(por_rut)}


def _estudio_de(lista, inicio):
    """Las columnas del estudio que corresponde a un tratamiento que empieza en
    `inicio`, o vacías."""
    vacio = ('', '', '', '', '', '', '', None)
    if not lista:
        return vacio
    tope = (_d(inicio) + timedelta(days=_ESTUDIO_DESPUES_DIAS)).isoformat()
    piso = (_d(inicio) - timedelta(days=_ESTUDIO_ANTES_DIAS)).isoformat()
    elegido = None
    for x in lista:                      # vienen ordenados por fecha
        if piso <= x['fecha'] <= tope:
            elegido = x
    if not elegido:
        return vacio
    return (elegido['id'], elegido['esqueletal'], elegido['biotipo'], elegido['molar_der'],
            elegido['molar_izq'], elegido['canina_der'], elegido['canina_izq'], elegido['anb'])


def proyectar_si_hace_falta(max_horas=6):
    """La proyección nocturna la mantiene al día; esto cubre el primer uso y el
    caso de que la nocturna haya fallado."""
    try:
        init_db()
        con = basedatos.conectar()
        try:
            fila = con.execute(
                "SELECT valor FROM meta WHERE clave='casos_proyeccion'").fetchone()
        finally:
            con.close()
        if fila and fila[0]:
            edad = fechas.ahora_chile() - datetime.fromisoformat(fila[0])
            if edad < timedelta(hours=max_horas):
                return None
    except Exception:
        pass
    return proyectar()


# ── Consultas ────────────────────────────────────────────────────────────────

def _pct(valores, q):
    if not valores:
        return None
    v = sorted(valores)
    k = (len(v) - 1) * q
    i = int(k)
    j = min(i + 1, len(v) - 1)
    return round(v[i] + (v[j] - v[i]) * (k - i), 1)


def _resumen(filas):
    """Estadística honesta: la duración solo con episodios TERMINADOS de inicio
    conocido, y nada de promedios con menos de MIN_CASOS."""
    medibles = [f for f in filas if f['estado'] in ('terminado', 'fase_terminada')
                and f['inicio_confiable']]
    dur = [f['meses'] for f in medibles if f['meses'] is not None]
    edades = [f['edad_inicio'] for f in filas if f['edad_inicio'] is not None]
    por_estado = {}
    for f in filas:
        por_estado[f['estado']] = por_estado.get(f['estado'], 0) + 1
    r = {
        'n': len(filas),
        'pacientes': len({f['rut'] for f in filas}),
        'por_estado': por_estado,
        'n_duracion': len(dur),
        'sin_edad': len(filas) - len(edades),
        'inicio_no_confiable': sum(1 for f in filas if not f['inicio_confiable']),
        'con_estudio': sum(1 for f in filas if f.get('id_estudio')),
        'min_casos': MIN_CASOS,
    }
    if len(dur) >= MIN_CASOS:
        r.update({'meses_mediana': _pct(dur, .5), 'meses_p25': _pct(dur, .25),
                  'meses_p75': _pct(dur, .75),
                  'meses_promedio': round(statistics.mean(dur), 1),
                  'controles_promedio': round(statistics.mean(
                      [f['n_controles'] for f in medibles]), 1),
                  'urgencias_promedio': round(statistics.mean(
                      [f['n_urgencias'] for f in medibles]), 1)})
    if len(edades) >= MIN_CASOS:
        r['edad_mediana'] = _pct(edades, .5)
    return r


def buscar(filtros=None, limite=200, offset=0):
    """Filtros (todos opcionales): doctor, familias (lista: el episodio debe tener
    TODAS), tipo, fase, estado, sexo, edad_min, edad_max, desde, hasta (fecha de
    inicio), solo_confiables, solo_terminados."""
    f = filtros or {}
    proyectar_si_hace_falta()
    where, args = ['1=1'], []
    if f.get('doctor'):
        where.append('e.doctor = ?'); args.append(f['doctor'])
    for campo in ('tipo', 'fase', 'estado', 'sexo'):
        if f.get(campo):
            where.append('e.%s = ?' % campo); args.append(f[campo])
    if f.get('edad_min') not in (None, ''):
        where.append('e.edad_inicio >= ?'); args.append(int(f['edad_min']))
    if f.get('edad_max') not in (None, ''):
        where.append('e.edad_inicio <= ?'); args.append(int(f['edad_max']))
    if f.get('desde'):
        where.append('e.inicio >= ?'); args.append(f['desde'])
    if f.get('hasta'):
        where.append('e.inicio <= ?'); args.append(f['hasta'])
    if f.get('solo_confiables'):
        where.append('e.inicio_confiable = 1')
    if f.get('solo_terminados'):
        where.append("e.estado IN ('terminado','fase_terminada')")
    for campo in ('esqueletal', 'biotipo'):
        if f.get(campo):
            where.append('e.%s = ?' % campo); args.append(f[campo])
    for sitio in ('molar', 'canina'):
        cl = f.get('clase_' + sitio)
        if cl in ('I', 'II', 'III'):
            op = 'OR' if f.get('lados') == 'alguno' else 'AND'
            where.append('(e.{s}_der = ? {op} e.{s}_izq = ?)'.format(s=sitio, op=op))
            args += [cl, cl]
    if f.get('con_estudio'):
        where.append("e.id_estudio != ''")
    palabras = [p for p in sin_tildes(f.get('texto') or '').lower().split() if len(p) >= 3][:5]
    for p in palabras:
        where.append('EXISTS (SELECT 1 FROM estudios_orto x WHERE x.id_ortodoncia = '
                     'e.id_estudio AND x.texto LIKE ?)')
        args.append('%' + p.replace('%', '').replace('_', '') + '%')
    for fam in f.get('familias') or []:
        if fam in FAMILIAS:
            where.append('EXISTS (SELECT 1 FROM episodio_aparatos a '
                         'WHERE a.episodio_id = e.id AND a.familia = ?)')
            args.append(fam)

    con = basedatos.conectar()
    try:
        try:
            nombres = {r[0]: ('%s %s' % (r[1] or '', r[2] or '')).strip()
                       for r in con.execute('SELECT rut, nombres, apellidos FROM pacientes')}
        except Exception:
            nombres = {}
        cur = con.execute('SELECT %s FROM episodios e WHERE %s ORDER BY e.inicio DESC' % (
            ','.join('e.' + c for c in _COLS), ' AND '.join(where)), args)
        filas = [dict(zip(_COLS, r)) for r in cur.fetchall()]
    finally:
        con.close()

    for fila in filas:
        fila['familias'] = json.loads(fila['familias'] or '[]')
        fila['nombre'] = nombres.get(fila['rut'], '')
    return {'ok': True, 'resumen': _resumen(filas), 'total': len(filas),
            'episodios': filas[offset:offset + limite],
            'familias': FAMILIAS}


def linea_tiempo(rut):
    """Todas las citas de ortodoncia del paciente (ocurridas o no) con lo que el
    buscador entendió de cada una, más sus episodios. Para revisar un caso a mano."""
    from scheduling import limpiar_rut
    rut = limpiar_rut(rut or '')
    if not rut:
        return {'ok': False, 'error': 'RUT inválido'}
    proyectar_si_hace_falta()
    con = basedatos.conectar()
    try:
        citas = con.execute(
            'SELECT fecha, hora, motivo, categoria, doctor, estado_norm FROM citas '
            'WHERE rut = ? ORDER BY fecha, hora', (rut,)).fetchall()
        eps = [dict(zip(_COLS, r)) for r in con.execute(
            'SELECT %s FROM episodios WHERE rut = ? ORDER BY orden' % ','.join(_COLS),
            (rut,)).fetchall()]
        aps = con.execute(
            'SELECT episodio_id, familia, motivo, fecha FROM episodio_aparatos '
            'WHERE episodio_id LIKE ? ORDER BY fecha', (rut + ':%',)).fetchall()
    finally:
        con.close()
    for e in eps:
        e['familias'] = json.loads(e['familias'] or '[]')
        e['aparatos'] = [{'familia': a[1], 'motivo': a[2], 'fecha': a[3]}
                         for a in aps if a[0] == e['id']]
    salida = []
    for c in citas:
        tipo, fam = tipo_cita(c[2], c[3])
        salida.append({'fecha': c[0], 'hora': (c[1] or '')[:5], 'motivo': c[2] or '',
                       'doctor': c[4] or '', 'estado': c[5] or '',
                       'tipo': tipo, 'familia': fam or ''})
    try:
        import estudios as _est
        ests = _est.de_paciente(rut)
    except Exception as e:
        log.warning('[casos] estudios del paciente: %r', e)
        ests = []
    return {'ok': True, 'rut': rut, 'citas': salida, 'episodios': eps, 'estudios': ests}


def motivos_sin_clasificar(limite=40):
    """Motivos de ortodoncia que el buscador no sabe leer (tipo 'otro'), con cuántas
    citas tienen. Para revisar si alguno es un aparato que falta en el diccionario."""
    kpi.init_db()
    con = basedatos.conectar()
    try:
        filas = con.execute(
            'SELECT motivo, categoria, COUNT(*) FROM citas WHERE doctor IN ({}) AND {} '
            'GROUP BY motivo, categoria'.format(
                ','.join('?' * len(DOCTORES_ORTO)), kpi._SQL_OCURRIO),
            DOCTORES_ORTO).fetchall()
    finally:
        con.close()
    out = {}
    for motivo, cat, n in filas:
        if tipo_cita(motivo, cat)[0] == 'otro':
            out[motivo] = out.get(motivo, 0) + n
    return sorted(({'motivo': m, 'citas': n} for m, n in out.items()),
                  key=lambda x: -x['citas'])[:limite]
