"""
sala_espera.py - La tele de la sala de espera (Ortodoncia Richard).

QUE ES
------
La tele de la sala de espera muestra videos arriba (humor sin sonido, intercalado
con videos educativos de la AAO) y una franja abajo con mensajes de la clinica
que van rotando, mas la hora y dos QR (resena en Google y agendar online).

Hay dos mitades, y a proposito viven en lugares distintos:

1. **Los videos NO pasan por este servidor.** Viven en una carpeta de Google
   Drive del Dr. ("Sala de espera", con subcarpetas "Humor" y "Educativos"). El
   mini PC conectado a la tele copia esa carpeta a su disco cada 15 minutos
   (rclone, la misma tecnica del respaldo de DIGITAL1) y los reproduce desde
   ahi. Por que: (a) guardarlos en Render cuesta por GB y gasta ancho de banda
   todo el dia; (b) leerlos directo desde Drive por internet falla con archivos
   grandes (Google interpone avisos de "no se pudo analizar"); (c) si se cae la
   fibra, la tele sigue andando con lo que ya copio. Ademas los videos de la
   AAO son material licenciado a socios: no deben terminar en este repo, que es
   PUBLICO, ni en un servidor publico.

2. **Los mensajes de la franja y la configuracion SI viven aca**, para editarlos
   desde la pestana "Sala de espera" del panel sin tocar la tele. El mini PC los
   pide cada 2 minutos y guarda la ultima copia, asi que un corte de internet
   tampoco deja la franja vacia.

El mini PC ademas manda un "latido" con la lista de videos que tiene. Con eso
el panel muestra (a) si la tele esta viva y (b) que videos hay, para poder
pausar uno sin borrarlo de Drive.

POR QUE /api/sala/pantalla y /api/sala/latido SON PUBLICAS
----------------------------------------------------------
Lo que devuelve /pantalla es literalmente lo que se ve en una tele en una sala
publica: textos de la clinica y dos URLs que ya estan en el sitio. Ningun dato
de pacientes. Ponerle token obligaria a cargar un secreto mas en un PC que esta
a la vista de cualquiera, sin proteger nada. El /latido solo guarda nombres de
archivo saneados (con tope de cantidad y largo) y la hora; lo peor que puede
hacer un tercero es que el panel muestre una lista de videos falsa. Ambas con
limite de solicitudes.

POR QUE NO TIENE ADAPTADOR EN clinico.ADAPTADORES (regla 9)
-----------------------------------------------------------
Los adaptadores proyectan a `eventos` lo que un sistema le hizo a un PACIENTE
(rut, fecha, estado). Este sistema no toca pacientes: no hay nada que cruzar.

Estado en el disco persistente (sala_espera.json, junto a patient_index.json).
backup.py lo respalda solo (respalda todo *.json de esa carpeta).
"""

import os
import re
import uuid
import logging
from pathlib import Path

import jsonstore
import fechas

log = logging.getLogger(__name__)

_BASE_DIR = Path(os.environ.get('PATIENT_INDEX_PATH',
                                Path(__file__).parent / 'patient_index.json')).parent
REGISTRO_PATH = Path(os.environ.get('SALA_ESPERA_PATH', _BASE_DIR / 'sala_espera.json'))

# Las dos subcarpetas de Drive que entiende la tele. Un video en otra carpeta se
# ignora (asi una carpeta "Borradores" dentro de Drive no sale en pantalla).
CARPETAS = ('Humor', 'Educativos')
EXTENSIONES_VIDEO = ('.mp4', '.webm', '.m4v', '.mov')

MAX_MENSAJES = 60
MAX_LARGO_MENSAJE = 160      # la franja es UNA linea en la tele: mas largo no se lee
MAX_VIDEOS_LATIDO = 500
MAX_LARGO_NOMBRE = 200

CONFIG_DEFAULT = {
    # Cada cuantos videos de humor entra uno educativo. 0 = solo humor; si no hay
    # humor, la tele pasa solo los educativos.
    'cada_cuantos_humor': 3,
    # Segundos que queda cada mensaje en la franja antes de pasar al siguiente.
    'segundos_mensaje': 12,
    'mostrar_hora': True,
    'mostrar_qr_resena': True,
    'url_resena': 'https://g.page/r/CfYPKRCc7nsxEBM/review',   # misma que nps.py
    'mostrar_qr_agenda': True,
    'url_agenda': 'https://www.ortodonciarichard.cl/#agendar',
    # Videos con sonido o silenciados. Por defecto silenciados: en una sala de
    # espera el sonido molesta y, en Chile, la musica en lugar publico paga SCD.
    'con_sonido': False,
}

# Mensajes de partida, para que la tele no arranque con la franja vacia. Se
# editan o borran desde el panel.
MENSAJES_INICIALES = [
    'Agenda tu próximo control online en ortodonciarichard.cl',
    'Con brackets: cepíllate después de cada comida y usa cepillo interproximal',
    'Con alineadores: sácatelos para comer y lávate los dientes antes de volver a ponerlos',
    '¿Se te soltó un bracket o te molesta un alambre? Escríbenos por WhatsApp',
    '¿Te gustó la atención? Déjanos tu reseña en Google escaneando el código QR',
]

_DEFAULT = {'mensajes': None, 'config': {}, 'pausados': [], 'tele': {}}
_STORE = jsonstore.JsonStore(REGISTRO_PATH, indent=2, default=_DEFAULT)

_FECHA_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')


class ErrorSala(ValueError):
    """Error de validacion: el texto lo lee una persona en el panel."""


# ── Lectura ───────────────────────────────────────────────────────────────

def _mensaje_nuevo(texto, desde='', hasta='', activo=True):
    return {'id': uuid.uuid4().hex[:10], 'texto': texto, 'desde': desde,
            'hasta': hasta, 'activo': bool(activo),
            'creado': fechas.ahora_chile().strftime('%Y-%m-%d %H:%M')}


def _normalizar(datos):
    """Completa lo que falte. `mensajes is None` = nunca se guardo nada: se
    siembran los iniciales. Una lista vacia es una decision del usuario y se
    respeta."""
    if not isinstance(datos, dict):
        datos = {}
    if datos.get('mensajes') is None:
        datos['mensajes'] = [_mensaje_nuevo(t) for t in MENSAJES_INICIALES]
    cfg = dict(CONFIG_DEFAULT)
    cfg.update({k: v for k, v in (datos.get('config') or {}).items() if k in CONFIG_DEFAULT})
    datos['config'] = cfg
    datos.setdefault('pausados', [])
    datos.setdefault('tele', {})
    return datos


def cargar():
    datos = _STORE.load()
    if not isinstance(datos, dict) or datos.get('mensajes') is None:
        # Primera vez: los mensajes iniciales se GUARDAN al sembrarlos. Si solo se
        # devolvieran, cada lectura inventaria ids nuevos y el panel no podria
        # borrar ni mover ninguno ("ese mensaje ya no existe").
        return _STORE.actualizar(_normalizar)
    return _normalizar(datos)


def _actualizar(fn):
    def _envuelta(datos):
        datos = _normalizar(datos)
        fn(datos)
        return datos
    return _STORE.actualizar(_envuelta)


def vigente(msg, hoy=None):
    """Si el mensaje se muestra hoy: activo y dentro de sus fechas (inclusive)."""
    if not msg.get('activo'):
        return False
    hoy = hoy or fechas.hoy_chile().isoformat()
    if msg.get('desde') and hoy < msg['desde']:
        return False
    if msg.get('hasta') and hoy > msg['hasta']:
        return False
    return True


def estado_mensaje(msg, hoy=None):
    """Para el panel: 'en pantalla', 'apagado', 'programado' o 'vencido'."""
    hoy = hoy or fechas.hoy_chile().isoformat()
    if not msg.get('activo'):
        return 'apagado'
    if msg.get('desde') and hoy < msg['desde']:
        return 'programado'
    if msg.get('hasta') and hoy > msg['hasta']:
        return 'vencido'
    return 'en pantalla'


def _qr_svg(url):
    """QR como data URI SVG. Va dentro del JSON para que el mini PC lo guarde
    con el resto y lo siga mostrando sin internet."""
    if not url:
        return ''
    try:
        import segno
    except ImportError:
        return ''
    try:
        return segno.make(url, error='m').svg_data_uri(border=1, dark='#0b2545', light='#ffffff')
    except Exception as e:
        log.warning('[sala] no se pudo armar el QR de %r: %r', url, e)
        return ''


def pantalla(hoy=None):
    """Lo que pide la tele: mensajes vigentes hoy, configuracion, videos
    pausados y los QR ya armados."""
    d = cargar()
    cfg = d['config']
    return {
        'mensajes': [m['texto'] for m in d['mensajes'] if vigente(m, hoy)],
        'config': {k: cfg[k] for k in ('cada_cuantos_humor', 'segundos_mensaje',
                                       'mostrar_hora', 'con_sonido')},
        'qr_resena': _qr_svg(cfg['url_resena']) if cfg['mostrar_qr_resena'] else '',
        'qr_agenda': _qr_svg(cfg['url_agenda']) if cfg['mostrar_qr_agenda'] else '',
        'pausados': list(d['pausados']),
    }


def admin(hoy=None):
    """Todo, para la pestana del panel."""
    d = cargar()
    hoy = hoy or fechas.hoy_chile().isoformat()
    mensajes = [dict(m, estado=estado_mensaje(m, hoy)) for m in d['mensajes']]
    tele = dict(d['tele'])
    pausados = set(d['pausados'])
    tele['videos'] = [dict(v, pausado=v['ruta'] in pausados)
                      for v in tele.get('videos', [])]
    return {'mensajes': mensajes, 'config': d['config'], 'tele': tele,
            'pausados': sorted(pausados), 'hoy': hoy}


# ── Escritura (panel) ─────────────────────────────────────────────────────

def _limpiar_fecha(valor, nombre):
    valor = (valor or '').strip()
    if valor and not _FECHA_RE.match(valor):
        raise ErrorSala(f'La fecha "{nombre}" no es válida.')
    return valor


def guardar_mensaje(texto, desde='', hasta='', activo=True, id_=None):
    """Crea (sin id) o edita (con id) un mensaje. Devuelve el mensaje."""
    texto = ' '.join((texto or '').split())
    if not texto:
        raise ErrorSala('El mensaje está vacío.')
    if len(texto) > MAX_LARGO_MENSAJE:
        raise ErrorSala(f'El mensaje es muy largo ({len(texto)} letras). En la tele se '
                        f'lee bien hasta {MAX_LARGO_MENSAJE}.')
    desde = _limpiar_fecha(desde, 'desde')
    hasta = _limpiar_fecha(hasta, 'hasta')
    if desde and hasta and hasta < desde:
        raise ErrorSala('La fecha "hasta" es anterior a "desde".')

    resultado = {}

    def _fn(d):
        if id_:
            for m in d['mensajes']:
                if m['id'] == id_:
                    m.update(texto=texto, desde=desde, hasta=hasta, activo=bool(activo))
                    resultado.update(m)
                    return
            raise ErrorSala('Ese mensaje ya no existe (¿lo borró otra persona?).')
        if len(d['mensajes']) >= MAX_MENSAJES:
            raise ErrorSala(f'Ya hay {MAX_MENSAJES} mensajes. Borra alguno antes de agregar otro.')
        m = _mensaje_nuevo(texto, desde, hasta, activo)
        d['mensajes'].append(m)
        resultado.update(m)

    _actualizar(_fn)
    return resultado


def borrar_mensaje(id_):
    def _fn(d):
        antes = len(d['mensajes'])
        d['mensajes'] = [m for m in d['mensajes'] if m['id'] != id_]
        if len(d['mensajes']) == antes:
            raise ErrorSala('Ese mensaje ya no existe.')
    _actualizar(_fn)


def mover_mensaje(id_, direccion):
    """direccion: -1 sube, +1 baja. En los bordes no hace nada."""
    def _fn(d):
        ms = d['mensajes']
        i = next((k for k, m in enumerate(ms) if m['id'] == id_), None)
        if i is None:
            raise ErrorSala('Ese mensaje ya no existe.')
        j = i + (1 if direccion > 0 else -1)
        if 0 <= j < len(ms):
            ms[i], ms[j] = ms[j], ms[i]
    _actualizar(_fn)


def _limpiar_url(url):
    url = (url or '').strip()
    if url and not re.match(r'^https?://[^\s<>"]+$', url):
        raise ErrorSala('El enlace debe empezar con https://')
    return url


def guardar_config(cambios):
    cambios = cambios or {}
    limpio = {}
    if 'cada_cuantos_humor' in cambios:
        try:
            n = int(cambios['cada_cuantos_humor'])
        except (TypeError, ValueError):
            raise ErrorSala('"Cada cuántos videos de humor" debe ser un número.')
        limpio['cada_cuantos_humor'] = max(0, min(20, n))
    if 'segundos_mensaje' in cambios:
        try:
            n = int(cambios['segundos_mensaje'])
        except (TypeError, ValueError):
            raise ErrorSala('Los segundos por mensaje deben ser un número.')
        limpio['segundos_mensaje'] = max(5, min(60, n))
    for k in ('mostrar_hora', 'mostrar_qr_resena', 'mostrar_qr_agenda', 'con_sonido'):
        if k in cambios:
            limpio[k] = bool(cambios[k])
    for k in ('url_resena', 'url_agenda'):
        if k in cambios:
            limpio[k] = _limpiar_url(cambios[k])

    _actualizar(lambda d: d['config'].update(limpio))
    return cargar()['config']


def pausar_video(ruta, pausado=True):
    ruta = _limpiar_ruta_video(ruta)
    if not ruta:
        raise ErrorSala('Video no válido.')

    def _fn(d):
        s = set(d['pausados'])
        (s.add if pausado else s.discard)(ruta)
        d['pausados'] = sorted(s)
    _actualizar(_fn)


# ── Latido (mini PC) ──────────────────────────────────────────────────────

def _limpiar_ruta_video(ruta):
    """'Humor/clip 1.mp4' -> igual, si es valida. Cualquier otra cosa -> ''.
    Sin barras extra, sin '..', solo las dos carpetas conocidas."""
    ruta = str(ruta or '').replace('\\', '/').strip()
    if len(ruta) > MAX_LARGO_NOMBRE or '..' in ruta:
        return ''
    partes = ruta.split('/')
    if len(partes) != 2 or partes[0] not in CARPETAS or not partes[1]:
        return ''
    if not partes[1].lower().endswith(EXTENSIONES_VIDEO):
        return ''
    if any(c in partes[1] for c in '<>"\x00'):
        return ''
    return ruta


def registrar_latido(datos):
    """El mini PC avisa que esta vivo y que videos tiene. Guarda solo lo
    saneado; lo demas se descarta en silencio."""
    datos = datos if isinstance(datos, dict) else {}
    videos = []
    for v in (datos.get('videos') or [])[:MAX_VIDEOS_LATIDO]:
        if not isinstance(v, dict):
            continue
        ruta = _limpiar_ruta_video(v.get('ruta'))
        if not ruta:
            continue
        try:
            mb = round(float(v.get('mb') or 0), 1)
        except (TypeError, ValueError):
            mb = 0
        videos.append({'ruta': ruta, 'mb': max(0, min(mb, 100000))})
    reproduciendo = _limpiar_ruta_video(datos.get('reproduciendo'))
    ultima_copia = str(datos.get('ultima_copia') or '')[:40]

    tele = {'visto': fechas.ahora_chile().strftime('%Y-%m-%d %H:%M:%S'),
            'videos': videos, 'reproduciendo': reproduciendo,
            'ultima_copia': ultima_copia}
    _actualizar(lambda d: d.__setitem__('tele', tele))
    return {'ok': True, 'videos': len(videos)}
