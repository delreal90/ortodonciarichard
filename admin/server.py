"""
Panel de Administración — Ortodoncia Richard
Ejecutar: python admin/server.py
Abrir: http://localhost:5001
"""

import os
import re
import hmac
import json
import difflib
import hashlib
import logging
import secrets
import shutil
import subprocess
from pathlib import Path
from flask import Flask, request, jsonify, send_from_directory
from werkzeug.utils import secure_filename
from bs4 import BeautifulSoup

# Logging configurable por env var (LOG_LEVEL): default WARNING = comportamiento
# actual de siempre. Se puede subir a INFO en Render por un rato sin tocar
# codigo, para diagnosticar un caso puntual -- OJO: en INFO tambien aparecen
# los logs de la libreria `requests`, asi que no se sube por defecto.
logging.basicConfig(level=os.getenv('LOG_LEVEL', 'WARNING'))
log = logging.getLogger(__name__)

# static_folder=None A PROPOSITO: con static_folder='.' Flask publicaba TODA la
# carpeta admin/ en /./<archivo> (verificado en produccion el 2026-10-07:
# /./server.py y /./scheduling_config.json respondian 200). Hoy los datos de
# pacientes y las claves viven en el disco persistente / env vars y daban 404,
# pero cualquier archivo que cayera en admin/ habria quedado publico. Cada
# pagina se sirve con su propia ruta (send_from_directory), nada usaba esto.
app = Flask(__name__, static_folder=None)

# Limite de tamaño del cuerpo de la petición (anti-DoS): la firma llega como PNG
# en base64; 3 MB es holgado para una firma y frena payloads gigantes.
app.config['MAX_CONTENT_LENGTH'] = 3 * 1024 * 1024

# Detrás del proxy de Render: hacer que request.remote_addr sea la IP real del
# cliente (la que Render pone en X-Forwarded-For), en vez de la IP del proxy.
# x_for=1 = confiamos en UN solo proxy (Render). Así el rate-limit por IP y el
# sello de firma electrónica usan la IP real y NO una X-Forwarded-For falsificada
# por el cliente (werkzeug toma la entrada que agregó el proxy de confianza).
try:
    from werkzeug.middleware.proxy_fix import ProxyFix
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)
except ImportError:
    pass

# Rate limiting: frena abusos/bots que podrian disparar el trafico (y el costo).
# Limite global por IP + limites mas estrictos en endpoints que llaman a DentiDesk.
# ⚠️ En Render, ProxyFix NO alcanza para saber quien es el visitante: el trafico
# a *.onrender.com entra por Cloudflare y luego por el balanceador de Render, asi
# que request.remote_addr (la ultima entrada de X-Forwarded-For) es una IP de
# Cloudflare que CAMBIA en cada request. Con eso de llave, ningun tope por IP
# funcionaba en produccion (medido 2026-10-08: 70 de 70 a /api/salud, tope 60/min)
# aunque en local si. Cloudflare pone la IP real en CF-Connecting-IP y la
# sobreescribe siempre (un cliente no puede fijarla porque no puede saltarse
# Cloudflare para llegar a Render). Sin ese header (local, pruebas) se usa
# remote_addr como siempre.
def _ip_cliente():
    return ((request.headers.get('CF-Connecting-IP') or '').strip()
            or request.remote_addr or '?')


def _rut_log(rut):
    """RUT para los logs: solo los ultimos 4 caracteres. Los logs de Render los
    ve mas gente y duran mas que la base; alcanza para ubicar el caso."""
    limpio = ''.join(ch for ch in str(rut or '') if ch.isalnum())
    return '...' + limpio[-4:] if limpio else '(sin rut)'


def _fuente_ip():
    """Que dato se usa como IP del visitante (para /api/salud, sin el valor)."""
    return 'cf-connecting-ip' if request.headers.get('CF-Connecting-IP') else 'remote_addr'


try:
    from flask_limiter import Limiter
    limiter = Limiter(_ip_cliente, app=app,
                      default_limits=["600 per hour", "60 per minute"],
                      storage_uri="memory://")
except ImportError:
    limiter = None

def rate_limit(spec):
    """Decorador de limite por endpoint (no-op si flask-limiter no esta)."""
    def deco(f):
        return limiter.limit(spec)(f) if limiter else f
    return deco

# CORS: sitio publicado + localhost (el panel admin corre local y consulta el
# backend de Render para stats/consentimientos). Los orígenes localhost son de
# bajo riesgo porque TODOS los endpoints sensibles exigen ADMIN_TOKEN/KIOSK_TOKEN,
# y CORS solo controla lectura desde JS del navegador, no llamadas servidor a
# servidor. La whitelist es exacta (no comodines).
_ALLOWED_ORIGINS = {
    'https://delreal90.github.io',
    'https://ortodonciarichard.cl',
    'https://www.ortodonciarichard.cl',
    'http://localhost:3000', 'http://127.0.0.1:3000',
    'http://localhost:3050', 'http://127.0.0.1:3050',
    'http://localhost:5001', 'http://127.0.0.1:5001',
}
@app.after_request
def _cors(resp):
    origin = request.headers.get('Origin', '')
    if origin in _ALLOWED_ORIGINS:
        resp.headers['Access-Control-Allow-Origin'] = origin
    resp.headers['Access-Control-Allow-Headers'] = 'Content-Type, X-Admin-Token, X-Kiosk-Token, X-Compras-Token, X-Print-Token'
    resp.headers['Access-Control-Allow-Methods'] = 'GET, POST, OPTIONS'
    resp.headers.add('Vary', 'Origin')
    return resp


# Cabeceras de proteccion (auditoria 2026-11-10: no habia ninguna).
#  - nosniff: el navegador no "adivina" el tipo de un archivo subido.
#  - frame-ancestors/X-Frame-Options: ninguna pagina ajena puede incrustar el
#    panel, Compras o la firma de consentimientos (clickjacking). 'self' porque
#    /seguro muestra su PDF en un iframe del mismo origen.
#  - Referrer-Policy: los links con ?token= no viajan completos a otros sitios.
#  - no-store en JSON: respuestas con datos de pacientes no quedan en cache.
#  - HSTS solo en Render (en local se trabaja por http).
# ⚠️ NO hay 'script-src': panel.html, compras.html y las paginas de firma usan
# scripts y onclick en linea. Restringirlos sin reescribirlas las deja en blanco.
@app.after_request
def _cabeceras_seguridad(resp):
    h = resp.headers
    h.setdefault('X-Content-Type-Options', 'nosniff')
    h.setdefault('X-Frame-Options', 'SAMEORIGIN')
    h.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
    h.setdefault('Content-Security-Policy',
                 "frame-ancestors 'self'; object-src 'none'; base-uri 'self'")
    # camera=(self): Compras escanea codigos con la camara del celular.
    h.setdefault('Permissions-Policy', 'geolocation=(), microphone=(), camera=(self)')
    if resp.mimetype == 'application/json':
        h.setdefault('Cache-Control', 'no-store')
    if EN_RENDER:
        h.setdefault('Strict-Transport-Security', 'max-age=31536000')
    return resp

@app.route('/api/<path:_any>', methods=['OPTIONS'])
def _cors_preflight(_any):
    return ('', 204)

BASE = Path(__file__).parent.parent  # carpeta ortodonciarichard/
INDEX = BASE / 'index.html'
IMAGES = BASE / 'images'
MAINJS = BASE / 'js' / 'main.js'

EN_RENDER = bool(os.environ.get('RENDER'))

# Rutas de administración bloqueadas en producción (Render solo expone /api/agenda/*)
# ⚠️ UN SOLO mecanismo: agregar el path ACÁ, nunca un `if EN_RENDER` suelto dentro de la
# función. Tener dos mecanismos fue exactamente lo que dejó /api/upload sin ninguno de los
# dos (abierto en producción). Si agregas una ruta de administración, súmala a este set.
RUTAS_SOLO_LOCAL = {'/api/info', '/api/equipo', '/api/casos', '/api/faq',
                    '/api/doctores', '/api/equipo/agregar', '/api/equipo/eliminar',
                    '/api/publicar', '/api/scheduling-config', '/api/upload',
                    '/api/galeria', '/api/galeria/agregar', '/api/galeria/eliminar',
                    '/api/galeria/renombrar', '/api/galeria/reordenar'}

# Extensiones aceptadas al subir un archivo por /api/upload.
EXTENSIONES_SUBIDA = {'.jpg', '.jpeg', '.png', '.webp', '.gif', '.mp4', '.webm'}

@app.before_request
def bloquear_admin_en_produccion():
    if EN_RENDER and request.path in RUTAS_SOLO_LOCAL:
        return jsonify({'error': 'No disponible en producción'}), 403

# ── Utilidades ─────────────────────────────────────────────────────────────

def read_html():
    return BeautifulSoup(INDEX.read_text(encoding='utf-8'), 'html.parser')

def write_html(soup):
    INDEX.write_text(str(soup), encoding='utf-8')

def arg_int(nombre, default=0, minimo=None, maximo=None):
    """Lee un parametro numerico de la query string sin reventar. Un '?offset=abc'
    lanzaba ValueError y Flask devolvia su pagina HTML de error 500 en medio del
    flujo de agendar hora — el frontend espera JSON y se rompia."""
    try:
        v = int(request.args.get(nombre, default) or default)
    except (TypeError, ValueError):
        v = default
    if minimo is not None:
        v = max(minimo, v)
    if maximo is not None:
        v = min(maximo, v)
    return v

# ── Rutas estáticas ─────────────────────────────────────────────────────────

@app.route('/')
def index():
    # En producción (Render) solo exponemos la API. El panel es solo local.
    if os.environ.get('RENDER'):
        return jsonify({'ok': True, 'servicio': 'Ortodoncia Richard API'}), 200
    return send_from_directory('.', 'panel.html')

@app.route('/images/<path:filename>')
def serve_image(filename):
    if os.environ.get('RENDER'):
        return jsonify({'error': 'No disponible en producción'}), 403
    return send_from_directory(str(IMAGES), filename)

# ══════════════════════════════════════════════════════════════════════════════
# 1. FOTOS — subir imágenes
# ══════════════════════════════════════════════════════════════════════════════

@app.route('/api/upload', methods=['POST'])
def upload():
    f = request.files.get('file')
    target = request.form.get('target', '')  # ej: "dr-alberto-del-real.jpeg"
    if not f or not target:
        return jsonify({'ok': False, 'error': 'Faltan datos'})
    # `target` viene del navegador: sanear SIEMPRE antes de tocar el disco. Sin esto un
    # target con '../' escribe fuera de images/ (la carpeta del sitio entero).
    nombre = secure_filename(target)
    if not nombre or Path(nombre).suffix.lower() not in EXTENSIONES_SUBIDA:
        return jsonify({'ok': False, 'error': 'Nombre o formato de archivo no permitido'}), 400
    dest = (IMAGES / nombre).resolve()
    if dest.parent != IMAGES.resolve():   # cinturón y tirantes
        return jsonify({'ok': False, 'error': 'Ruta inválida'}), 400
    f.save(str(dest))
    return jsonify({'ok': True, 'path': f'images/{nombre}'})

# ══════════════════════════════════════════════════════════════════════════════
# 2. INFO CLÍNICA — leer y editar textos básicos
# ══════════════════════════════════════════════════════════════════════════════

@app.route('/api/info', methods=['GET'])
def get_info():
    soup = read_html()
    data = {}
    # Teléfono
    tel = soup.find('a', href=re.compile(r'tel:'))
    data['telefono'] = tel.get_text(strip=True) if tel else ''
    # WhatsApp
    wa = soup.find('a', href=re.compile(r'wa\.me'))
    data['whatsapp'] = wa['href'].split('wa.me/')[1].split('?')[0] if wa else ''
    # Horario
    horario = soup.find(string=re.compile(r'Lunes a Viernes'))
    data['horario'] = horario.strip() if horario else ''
    # Dirección
    addr = soup.find('address')
    data['direccion'] = addr.get_text(' ', strip=True) if addr else ''
    return jsonify(data)

@app.route('/api/info', methods=['POST'])
def set_info():
    data = request.json
    content = INDEX.read_text(encoding='utf-8')

    if data.get('horario'):
        content = re.sub(
            r'Lunes a Viernes[^<]*',
            data['horario'],
            content
        )
    if data.get('telefono'):
        content = re.sub(
            r'(<a[^>]*tel:[^>]*>)[^<]*(</a>)',
            rf'\g<1>{data["telefono"]}\g<2>',
            content
        )
    INDEX.write_text(content, encoding='utf-8')
    return jsonify({'ok': True})

# ══════════════════════════════════════════════════════════════════════════════
# 3. EQUIPO — leer y editar nombres/roles del staff
# ══════════════════════════════════════════════════════════════════════════════

@app.route('/api/equipo', methods=['GET'])
def get_equipo():
    soup = read_html()
    result = []
    for tab_id in ['tab-especialistas', 'tab-secretaria', 'tab-asistentes', 'tab-laboratorio']:
        tab = soup.find(id=tab_id)
        if not tab:
            continue
        for card in tab.find_all(class_='team-card'):
            info = card.find(class_='team-info')
            photo_div = card.find(class_='team-photo')
            img = photo_div.find('img') if photo_div else None
            placeholder = photo_div.get('data-initials') if photo_div else None
            member = {
                'tab': tab_id.replace('tab-', ''),
                'nombre': info.find('h3').get_text(strip=True) if info and info.find('h3') else '',
                'rol': info.find(class_='team-role').get_text(strip=True) if info and info.find(class_='team-role') else '',
                'foto': img['src'] if img else None,
                'placeholder': placeholder,
            }
            result.append(member)
    return jsonify(result)

@app.route('/api/equipo', methods=['POST'])
def set_equipo():
    """Actualiza nombre, rol y foto de un miembro del equipo"""
    data = request.json
    # data: {tab, nombre_actual, nombre_nuevo, rol_nuevo, foto_nueva}
    soup = read_html()
    tab = soup.find(id=f'tab-{data["tab"]}')
    if not tab:
        return jsonify({'ok': False, 'error': 'Tab no encontrado'})

    for card in tab.find_all(class_='team-card'):
        info = card.find(class_='team-info')
        h3 = info.find('h3') if info else None
        if h3 and h3.get_text(strip=True) == data.get('nombre_actual', ''):
            if data.get('nombre_nuevo'):
                h3.string = data['nombre_nuevo']
            rol_el = info.find(class_='team-role')
            if rol_el and data.get('rol_nuevo'):
                rol_el.string = data['rol_nuevo']
            if data.get('foto_nueva'):
                photo_div = card.find(class_='team-photo')
                if photo_div:
                    img = photo_div.find('img')
                    if img:
                        img['src'] = data['foto_nueva']
                        img['alt'] = data.get('nombre_nuevo', data['nombre_actual'])
                    else:
                        # Era placeholder — reemplazar por img real
                        photo_div.clear()
                        photo_div['class'] = ['team-photo']
                        if photo_div.get('data-initials'):
                            del photo_div['data-initials']
                        new_img = BeautifulSoup(
                            f'<img src="{data["foto_nueva"]}" alt="{data.get("nombre_nuevo", data["nombre_actual"])}">',
                            'html.parser'
                        )
                        photo_div.append(new_img)
            break

    write_html(soup)

    # Si es doctor (tab especialistas), sincronizar también en doctorData de main.js
    tab_id = data.get('tab', '')
    if tab_id == 'especialistas':
        doctors = read_doctor_data()
        nombre_buscar = data.get('nombre_nuevo') or data.get('nombre_actual', '')
        doc = next((d for d in doctors.values() if d.get('name') == nombre_buscar), None)
        if doc:
            if data.get('nombre_nuevo'):
                doc['name'] = data['nombre_nuevo']
            if data.get('rol_nuevo'):
                doc['role'] = data['rol_nuevo']
            if data.get('foto_nueva'):
                doc['photo'] = data['foto_nueva']
            write_doctor_data(doctors)

    return jsonify({'ok': True})

# ══════════════════════════════════════════════════════════════════════════════
# 4. CASOS CLÍNICOS — leer, editar y agregar
# ══════════════════════════════════════════════════════════════════════════════

@app.route('/api/casos', methods=['GET'])
def get_casos():
    soup = read_html()
    section = soup.find(id='tratamientos')
    result = []
    if section:
        for card in section.find_all(class_='treatment-card'):
            if 'treatment-card-cta' in card.get('class', []):
                continue
            img = card.find('img')
            h3 = card.find('h3')
            p = card.find('p')
            result.append({
                'foto': img['src'] if img else '',
                'titulo': h3.get_text(strip=True) if h3 else '',
                'descripcion': p.get_text(strip=True) if p else '',
            })
    return jsonify(result)

@app.route('/api/casos', methods=['POST'])
def set_casos():
    """Agrega un caso nuevo o actualiza uno existente"""
    data = request.json
    soup = read_html()
    section = soup.find(id='tratamientos')
    grid = section.find(class_='treatments-grid') if section else None
    if not grid:
        return jsonify({'ok': False, 'error': 'No se encontró la grilla de tratamientos'})

    if data.get('accion') == 'agregar':
        # Insertar antes del card CTA
        cta = grid.find(class_='treatment-card-cta')
        new_card = BeautifulSoup(f'''
        <div class="treatment-card reveal">
            <div class="treatment-image">
                <img src="{data['foto']}" alt="{data['titulo']}">
                <div class="treatment-overlay"><span>Caso clínico</span></div>
            </div>
            <div class="treatment-body">
                <h3>{data['titulo']}</h3>
                <p>{data['descripcion']}</p>
            </div>
        </div>''', 'html.parser')
        if cta:
            cta.insert_before(new_card)
        else:
            grid.append(new_card)

    elif data.get('accion') == 'editar':
        for card in grid.find_all(class_='treatment-card'):
            h3 = card.find('h3')
            if h3 and h3.get_text(strip=True) == data.get('titulo_actual'):
                if data.get('titulo'): h3.string = data['titulo']
                p = card.find('p')
                if p and data.get('descripcion'): p.string = data['descripcion']
                img = card.find('img')
                if img and data.get('foto'):
                    img['src'] = data['foto']
                    img['alt'] = data.get('titulo', data['titulo_actual'])
                break

    elif data.get('accion') == 'eliminar':
        for card in grid.find_all(class_='treatment-card'):
            h3 = card.find('h3')
            if h3 and h3.get_text(strip=True) == data.get('titulo'):
                card.decompose()
                break

    write_html(soup)
    return jsonify({'ok': True})

# ══════════════════════════════════════════════════════════════════════════════
# 5. FAQ — leer, editar, agregar, eliminar
# ══════════════════════════════════════════════════════════════════════════════

@app.route('/api/faq', methods=['GET'])
def get_faq():
    soup = read_html()
    result = []
    for tab_content in soup.find_all(class_='faq-content'):
        tab_id = tab_content.get('id', '')
        for item in tab_content.find_all(class_='acc-item'):
            btn = item.find(class_='acc-btn')
            body = item.find(class_='acc-body')
            if btn and body:
                pregunta = btn.get_text(strip=True)
                # quitar el texto del ícono chevron si está como texto
                pregunta = re.sub(r'\s*$', '', pregunta).strip()
                result.append({
                    'tab': tab_id,
                    'pregunta': pregunta,
                    'respuesta': body.get_text(' ', strip=True),
                })
    return jsonify(result)

@app.route('/api/faq', methods=['POST'])
def set_faq():
    data = request.json
    soup = read_html()

    if data.get('accion') == 'agregar':
        tab_content = soup.find(id=data['tab'])
        if not tab_content:
            return jsonify({'ok': False, 'error': 'Tab no encontrado'})
        new_item = BeautifulSoup(f'''
        <div class="acc-item">
            <button class="acc-btn">{data['pregunta']} <i class="fas fa-chevron-down"></i></button>
            <div class="acc-body"><p>{data['respuesta']}</p></div>
        </div>''', 'html.parser')
        tab_content.append(new_item)

    elif data.get('accion') == 'editar':
        for item in soup.find_all(class_='acc-item'):
            btn = item.find(class_='acc-btn')
            if btn and data['pregunta_actual'] in btn.get_text():
                btn.clear()
                btn.append(BeautifulSoup(f'{data["pregunta_nueva"]} <i class="fas fa-chevron-down"></i>', 'html.parser'))
                body = item.find(class_='acc-body')
                if body:
                    body.clear()
                    body.append(BeautifulSoup(f'<p>{data["respuesta"]}</p>', 'html.parser'))
                break

    elif data.get('accion') == 'eliminar':
        for item in soup.find_all(class_='acc-item'):
            btn = item.find(class_='acc-btn')
            if btn and data['pregunta'] in btn.get_text():
                item.decompose()
                break

    write_html(soup)
    return jsonify({'ok': True})

# ══════════════════════════════════════════════════════════════════════════════
# 6. CV DOCTORES — leer y editar doctorData en main.js
# ══════════════════════════════════════════════════════════════════════════════

def read_doctor_data():
    """Extrae doctorData de main.js parseando campo a campo"""
    js = MAINJS.read_text(encoding='utf-8')
    result = {}

    # Extraer el bloque completo entre "const doctorData = {" y el cierre "};"
    start = js.find('const doctorData = {')
    if start == -1:
        return {}
    # Encontrar el cierre balanceado
    depth = 0
    end = start
    for i, ch in enumerate(js[start:], start):
        if ch == '{': depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0:
                end = i + 1
                break
    block = js[start:end]

    # Detectar todos los IDs de doctores dinámicamente
    doc_ids = re.findall(r'\n    (\w+):\s*\{', block)

    for doc_id in doc_ids:
        # Extraer el sub-bloque de cada doctor
        d_start = block.find(f'\n    {doc_id}: {{')
        if d_start == -1:
            continue
        d_depth = 0
        d_end = d_start
        for i, ch in enumerate(block[d_start:], d_start):
            if ch == '{': d_depth += 1
            elif ch == '}':
                d_depth -= 1
                if d_depth == 0:
                    d_end = i + 1
                    break
        doc_block = block[d_start:d_end]

        def get_str(field, b=doc_block):
            r = re.search(rf"{field}:\s*'((?:[^'\\]|\\.)*)'", b)
            return r.group(1).replace("\\'", "'") if r else ''

        def get_arr(field, b=doc_block):
            r = re.search(rf"{field}:\s*\[(.*?)\]", b, re.DOTALL)
            if not r: return []
            return [i.replace("\\'", "'") for i in re.findall(r"'((?:[^'\\]|\\.)*)'", r.group(1))]

        result[doc_id] = {
            'name':        get_str('name'),
            'role':        get_str('role'),
            'photo':       get_str('photo'),
            'bio':         get_str('bio'),
            'memberships': get_arr('memberships'),
            'education':   get_arr('education'),
            'specialties': get_arr('specialties'),
        }
    return result

def write_doctor_data(data):
    """Reemplaza doctorData en main.js con los nuevos datos"""
    js = MAINJS.read_text(encoding='utf-8')

    def to_js_array(lst):
        items = ',\n            '.join(f"'{item}'" for item in lst)
        return f'[\n            {items},\n        ]'

    entries = []
    for key, d in data.items():
        education = to_js_array(d.get('education', []))
        specialties = to_js_array(d.get('specialties', []))
        memberships = to_js_array(d.get('memberships', []))
        bio = d.get('bio', '').replace("'", "\\'")
        entry = f"""    {key}: {{
        name:        '{d.get("name", "")}',
        role:        '{d.get("role", "")}',
        photo:       '{d.get("photo", "")}',
        memberships: {memberships},
        bio:         '{bio}',
        education: {education},
        specialties: {specialties},
    }}"""
        entries.append(entry)

    new_block = 'const doctorData = {\n' + ',\n'.join(entries) + '\n};\n'
    js = re.sub(r'const doctorData\s*=\s*\{.*?\};\s*\n', new_block, js, flags=re.DOTALL)
    MAINJS.write_text(js, encoding='utf-8')

@app.route('/api/doctores', methods=['GET'])
def get_doctores():
    return jsonify(read_doctor_data())

@app.route('/api/doctores', methods=['POST'])
def set_doctores():
    data = request.json
    # data: {id: 'alberto', campo: 'bio'|'education'|'specialties'|'memberships'|'name'|'role', valor: ...}
    doctors = read_doctor_data()
    doc_id = data.get('id')
    if doc_id not in doctors:
        return jsonify({'ok': False, 'error': 'Doctor no encontrado'})
    campo = data.get('campo')
    valor = data.get('valor')
    doctors[doc_id][campo] = valor
    write_doctor_data(doctors)

    # Si cambiaron membresías, sincronizar badges en index.html
    if campo == 'memberships':
        soup = read_html()
        card = soup.find(attrs={'data-doctor-id': doc_id})
        if card:
            badges_div = card.find(class_='team-badges')
            if badges_div:
                badges_div.clear()
                for m in (valor if isinstance(valor, list) else []):
                    span = soup.new_tag('span', attrs={'class': 'team-badge'})
                    span.string = m
                    badges_div.append(span)
                write_html(soup)

    return jsonify({'ok': True})

# ══════════════════════════════════════════════════════════════════════════════
# 7. EQUIPO — agregar y eliminar miembros del staff
# ══════════════════════════════════════════════════════════════════════════════

TAB_ROLES = {
    'secretaria': 'Secretaria',
    'asistentes': 'Asistente Dental',
    'laboratorio': 'Laboratorio y Aseo',
}

@app.route('/api/equipo/agregar', methods=['POST'])
def agregar_miembro():
    data = request.json
    # data: {tab, nombre, rol}
    soup = read_html()
    tab = soup.find(id=f'tab-{data["tab"]}')
    if not tab:
        return jsonify({'ok': False, 'error': 'Tab no encontrado'})

    grid = tab.find(class_='team-grid') or tab.find(class_='team-grid team-grid-small')
    # Calcular siguiente placeholder
    existing = tab.find_all(class_='team-card')
    count = len(existing) + 1
    prefix = data['tab'][0].upper()  # S, A, L

    foto_html = ''
    if data.get('foto'):
        foto_html = f'<img src="{data["foto"]}" alt="{data["nombre"]}">'
    else:
        foto_html = '<div class="initials-circle"></div>'
        placeholder_attr = f'data-initials="{prefix}{count}"'

    if data.get('foto'):
        photo_div = f'<div class="team-photo">{foto_html}</div>'
    else:
        photo_div = f'<div class="team-photo placeholder-photo" {placeholder_attr}>{foto_html}</div>'

    if data['tab'] == 'especialistas':
        doc_id = re.sub(r'[^a-z]', '', data['nombre'].lower().split()[-1])
        card_extra = f'doctor-card" data-doctor-id="{doc_id}" role="button" tabindex="0'
        badges_html = '<div class="team-badges"></div>'
    else:
        card_extra = ''
        badges_html = ''

    new_card = BeautifulSoup(f'''
    <div class="team-card reveal {card_extra}">
        {photo_div}
        <div class="team-info">
            <h3>{data["nombre"]}</h3>
            <p class="team-role">{data.get("rol", TAB_ROLES.get(data["tab"], ""))}</p>
            {badges_html}
        </div>
    </div>''', 'html.parser')

    if grid:
        grid.append(new_card)
    else:
        tab.append(new_card)

    write_html(soup)

    # Si es especialista, agregar entrada básica en doctorData (main.js)
    if data['tab'] == 'especialistas':
        doc_id = re.sub(r'[^a-z]', '', data['nombre'].lower().split()[-1])  # apellido como key
        doctors = read_doctor_data()
        if doc_id not in doctors:
            doctors[doc_id] = {
                'name': data['nombre'],
                'role': data.get('rol', 'Ortodoncista'),
                'photo': data.get('foto', f'images/doctor-placeholder.jpg'),
                'memberships': [],
                'bio': '',
                'education': [],
                'specialties': [],
            }
            write_doctor_data(doctors)

    return jsonify({'ok': True})

@app.route('/api/equipo/eliminar', methods=['POST'])
def eliminar_miembro():
    data = request.json
    # data: {tab, nombre}
    soup = read_html()
    tab = soup.find(id=f'tab-{data["tab"]}')
    if not tab:
        return jsonify({'ok': False, 'error': 'Tab no encontrado'})

    for card in tab.find_all(class_='team-card'):
        info = card.find(class_='team-info')
        h3 = info.find('h3') if info else None
        if h3 and h3.get_text(strip=True) == data['nombre']:
            card.decompose()
            write_html(soup)

            # Si es especialista, eliminar también de doctorData (main.js)
            if data['tab'] == 'especialistas':
                doctors = read_doctor_data()
                # Buscar por nombre exacto
                to_delete = next((k for k, v in doctors.items() if v.get('name') == data['nombre']), None)
                if to_delete:
                    del doctors[to_delete]
                    write_doctor_data(doctors)

            return jsonify({'ok': True})

    return jsonify({'ok': False, 'error': 'Miembro no encontrado'})

# ══════════════════════════════════════════════════════════════════════════════
# 8. GIT — publicar cambios a GitHub
# ══════════════════════════════════════════════════════════════════════════════

@app.route('/api/publicar', methods=['POST'])
def publicar():
    data = request.json
    msg = data.get('mensaje', 'Actualización desde panel admin')
    try:
        subprocess.run(['git', 'add', '.'], cwd=str(BASE), check=True)
        commit = subprocess.run(['git', 'commit', '-m', msg], cwd=str(BASE), capture_output=True, text=True)
        if commit.returncode != 0:
            if 'nothing to commit' in commit.stdout or 'nothing to commit' in commit.stderr:
                return jsonify({'ok': True, 'detalle': 'No hay cambios nuevos para publicar.'})
            return jsonify({'ok': False, 'error': commit.stderr or commit.stdout})
        result = subprocess.run(['git', 'push'], cwd=str(BASE), capture_output=True, text=True)
        if result.returncode == 0:
            return jsonify({'ok': True, 'detalle': 'Publicado en GitHub Pages ✓'})
        else:
            return jsonify({'ok': False, 'error': result.stderr})
    except subprocess.CalledProcessError as e:
        return jsonify({'ok': False, 'error': str(e)})

# ══════════════════════════════════════════════════════════════════════════════
# 9. AGENDA DENTIDESK — disponibilidad, reserva y configuracion
# ══════════════════════════════════════════════════════════════════════════════

# Asegurar que la carpeta admin/ este en el path (gunicorn en Render
# puede ejecutar desde otra carpeta de trabajo).
import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fechas       # hoy_chile()/ahora_chile(). Render corre en UTC: un date.today()
                    # pelado ya es MANIANA entre las 20:00 y medianoche hora Chile.
import secretos     # llaves: en Render, una que falta CIERRA (ver secretos.py)
import memoria      # tope de 512 MB en Render: ver memoria.py. configurar() va ANTES
memoria.configurar()  # de lanzar los hilos (limita las arenas de malloc).
import scheduling
import dentidesk
import notify
import wa_cloud
import recordatorios_wa
import webhook_wa
import mensajes_libres
import recaptacion
import control_dental
import fotos_finales   # aviso de collage post-tratamiento, ver fotos_finales.py
import paciente_estado  # menu filtrado de la agenda online segun el estado clinico del paciente
import link_agenda      # links de agenda pre-cargados (F2 -> paciente), ver link_agenda.py
import nps
import seguimiento_pc
import reactivacion
import reporte_semanal
import kpi              # datamart de KPIs (copia local de la agenda), ver kpi.py
import clinico          # capa clinica y de eventos sobre la MISMA base, ver clinico.py
import basedatos        # duenio del archivo clinica.db (perfil de pacientes)
import backup
import vigilante_respaldos
from datetime import date, datetime, timedelta

# ── Solicitudes lentas + /api/salud (monitoreo) ──────────────────────────────
# Render corre 1 worker con poca CPU: cuando algo se pone lento, TODO se pone lento.
# Dejamos rastro de las solicitudes que tardan > 3 s. ⚠️ Se registra SOLO request.path,
# nunca la query string: ahi viajan los RUT de los pacientes.
import time as _time
from collections import deque as _deque
from flask import g as _g

_INICIO_PROCESO = fechas.ahora_chile()
_INICIO_MONO = _time.monotonic()
_LENTA_UMBRAL_S = 3.0
_LENTAS = _deque(maxlen=30)


@app.before_request
def _marcar_inicio_solicitud():
    _g._t0 = _time.monotonic()
    _g._rss0 = memoria.rss_mb()


@app.after_request
def _registrar_solicitud_lenta(resp):
    t0 = getattr(_g, '_t0', None)
    if t0 is not None:
        seg = _time.monotonic() - t0
        if seg > _LENTA_UMBRAL_S:
            app.logger.warning('lento: %s %s -> %s en %.1fs',
                               request.method, request.path, resp.status_code, seg)
            _LENTAS.append({'hora': fechas.ahora_chile().isoformat(timespec='seconds'),
                            'metodo': request.method, 'path': request.path,
                            'status': resp.status_code, 'seg': round(seg, 1)})
    # Que solicitud hizo subir la memoria (solo el path, nunca la query string).
    try:
        memoria.anotar_subida(f'{request.method} {request.path}',
                              getattr(_g, '_rss0', None), memoria.rss_mb())
    except Exception:
        pass
    return resp


@app.route('/api/salud', methods=['GET'])
def api_salud():
    """Monitoreo de salud SIN token: hora de arranque del proceso y solicitudes lentas
    recientes. Sin datos personales ni de pacientes."""
    lentas = list(_LENTAS)
    return jsonify({
        'ok': True,
        'inicio': _INICIO_PROCESO.isoformat(timespec='seconds'),
        'uptime_s': int(_time.monotonic() - _INICIO_MONO),
        'version': os.environ.get('RENDER_GIT_COMMIT', '')[:7],
        'lentas_recientes': len(lentas),
        'ultimas_lentas': lentas[-5:],
        # Diagnostico de los topes por IP, sin la IP: si 'ip_fuente' dice
        # remote_addr en Render, los topes vuelven a no funcionar.
        'topes_activos': limiter is not None,
        # Llaves obligatorias presentes y captcha encendido (sin decir cuales ni
        # sus valores). False en Render = hay funciones cerradas por configuracion.
        'secretos_ok': not secretos.faltantes(),
        'captcha_activo': bool(os.environ.get('TURNSTILE_SECRET', '').strip()),
        'ip_fuente': _fuente_ip(),
        # Respuestas de recepcion a mensajes de WhatsApp detectadas desde el
        # arranque. Si recepcion contesta y esto sigue en 0, Meta no avisa de
        # los mensajes de la bandeja y el correo sale siempre a los 5 min.
        'wa_respuestas_detectadas': mensajes_libres.respuestas_vistas(),
        # Memoria (limite de Render: 512 MB). 'subidas' = tareas o rutas que la
        # hicieron subir 25+ MB de una vez: ahi se busca la causa de un reinicio.
        # El scheduler tiene que vivir en el MISMO proceso que atiende (ver
        # _arrancar_scheduler_en_este_proceso): si es False en Render, los hilos
        # quedaron en otro proceso.
        'scheduler_aqui': _SCHEDULER_PID == os.getpid(),
        'memoria_mb': round(memoria.rss_mb() or 0),
        'memoria_pico': memoria.pico(),
        'memoria_subidas': list(memoria.SUBIDAS)[-10:],
    })


# Marcas diarias de los loops pesados (KPIs / proyeccion clinica). Viven en disco: antes
# eran variables en memoria y CADA reinicio del servidor (cada git push) entre las 03:00
# y las 17:00 relanzaba todo el trabajo pesado en pleno horario de atencion.
def _loops_estado_store():
    import jsonstore
    ruta = os.environ.get('LOOPS_ESTADO_PATH')
    if not ruta:
        ruta = Path(os.environ.get('PATIENT_INDEX_PATH', 'patient_index.json')
                    ).parent / 'loops_estado.json'
    return jsonstore.JsonStore(ruta, default={})


def _loop_marca_leer(clave):
    """Fecha ISO (YYYY-MM-DD) de la ultima corrida de `clave`, o None."""
    try:
        return (_loops_estado_store().load() or {}).get(clave)
    except Exception as e:
        app.logger.warning('loops_estado: no se pudo leer %s: %s', clave, e)
        return None


def _loop_marca_escribir(clave, iso):
    try:
        _loops_estado_store().actualizar(lambda d: d.__setitem__(clave, iso))
    except Exception as e:
        app.logger.warning('loops_estado: no se pudo guardar %s: %s', clave, e)

_DIAS = ['Lunes', 'Martes', 'Miercoles', 'Jueves', 'Viernes', 'Sabado', 'Domingo']
_MESES = ['', 'enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio', 'julio',
          'agosto', 'septiembre', 'octubre', 'noviembre', 'diciembre']

def _fecha_legible(d):
    return f'{_DIAS[d.weekday()]} {d.day} de {_MESES[d.month]}'

@app.route('/api/agenda/config', methods=['GET'])
def agenda_config():
    """Datos que el frontend necesita para armar el flujo: motivos + doctores
    (con su foto tomada de doctorData en main.js)."""
    cfg = scheduling.load_config()
    doctors = read_doctor_data()

    # Especialidades = las que tienen al menos un doctor que atiende online.
    activas = {dc['especialidad'] for k, dc in cfg['doctores'].items()
               if not k.startswith('_') and isinstance(dc, dict)
               and dc.get('atiende') and dc.get('especialidad')}
    especialidades = [{'key': k, 'label': v['label']}
                      for k, v in cfg['especialidades'].items()
                      if not k.startswith('_') and isinstance(v, dict) and k in activas]

    motivos = [{'key': k, 'label': v['label'], 'urgencia': v['urgencia'],
                'especialidad': v.get('especialidad', ''),
                # Flujos especiales (Estudio Integral): motivos ocultos del menu
                # + entrada compuesta que agenda 2 citas con separacion minima.
                'oculto': bool(v.get('oculto')),
                # 'solo_filtrado': el motivo NO va en el menu completo/fallback;
                # aparece solo cuando el estado del paciente lo incluye
                # (paciente_estado.clasificar) o cuando llega por link del F2.
                # Es un flag APARTE de 'oculto' a proposito: 'oculto' son los
                # sub-motivos del Estudio Integral, que nunca se eligen sueltos.
                'solo_filtrado': bool(v.get('solo_filtrado')),
                'compuesto': v.get('compuesto') or None,
                'separacion_min_dias': v.get('separacion_min_dias'),
                'solo_pacientes_existentes': bool(v.get('solo_pacientes_existentes'))}
               for k, v in cfg['motivos'].items()
               if not k.startswith('_') and isinstance(v, dict)]
    doctores = []
    for doc_id, dc in cfg['doctores'].items():
        if doc_id.startswith('_') or not isinstance(dc, dict) or not dc.get('atiende'):
            continue
        info = doctors.get(doc_id, {})
        doctores.append({
            'key': doc_id,
            'name': info.get('name', doc_id.title()),
            'role': info.get('role', ''),
            'photo': info.get('photo', ''),
            'especialidad': dc.get('especialidad', ''),
        })
    return jsonify({'especialidades': especialidades, 'motivos': motivos,
                    'doctores': doctores, 'mock': not cfg['dentidesk']['enabled'],
                    'turnstile_sitekey': os.environ.get('TURNSTILE_SITEKEY', ''),
                    'sabias_que': [s for s in (cfg.get('sabias_que') or []) if isinstance(s, str) and s.strip()]})

# Tope de RUT DISTINTOS por IP (dispositivo) y por hora, comun a /paciente y
# /citas-futuras. El 10/min de cada ruta frena la rafaga; esto frena el barrido
# lento (10/min son 600 RUT por hora). 20 alcanza para una familia que agenda a
# varios hijos y para reintentos: repetir un RUT ya visto no cuenta. Al pasarse
# responde 429 con 'codigo' -> el frontend NO reintenta y sigue como paciente
# nuevo (sin datos precargados), asi que una persona real igual puede agendar.
# En memoria: un solo worker en Render; un reinicio solo lo resetea.
import threading as _threading_mod

TOPE_RUTS_POR_HORA = 20
_RUTS_POR_IP = {}            # ip -> {rut_limpio: monotonic de la primera vez}
_RUTS_POR_IP_LOCK = _threading_mod.Lock()


def _tope_ruts_excedido(rut):
    """True si esta IP ya consulto TOPE_RUTS_POR_HORA RUT distintos en la ultima
    hora y `rut` es uno nuevo. Registra el RUT si no se excede. Con ADMIN_TOKEN
    valido nunca se excede (pruebas y herramientas internas)."""
    if os.environ.get('ADMIN_TOKEN') and _check_admin_token():
        return False
    ahora = _time.monotonic()
    ip = _ip_cliente()
    clave = scheduling.limpiar_rut(rut)
    with _RUTS_POR_IP_LOCK:
        vistos = {r: t for r, t in _RUTS_POR_IP.get(ip, {}).items() if ahora - t < 3600}
        if clave not in vistos and len(vistos) >= TOPE_RUTS_POR_HORA:
            _RUTS_POR_IP[ip] = vistos
            return True
        vistos.setdefault(clave, ahora)
        _RUTS_POR_IP[ip] = vistos
        if len(_RUTS_POR_IP) > 5000:   # poda de IPs sin actividad reciente
            for k in [k for k, v in _RUTS_POR_IP.items()
                      if not v or ahora - max(v.values()) >= 3600]:
                _RUTS_POR_IP.pop(k, None)
    return False


def _respuesta_tope_ruts():
    app.logger.warning('tope de RUT por hora alcanzado desde una IP (%d distintos)',
                       TOPE_RUTS_POR_HORA)
    return jsonify({'ok': False, 'codigo': 'tope_rut',
                    'error': 'Demasiadas consultas desde este dispositivo. '
                             'Intente nuevamente en una hora.'}), 429


# 10/min: es un oraculo de "existe este RUT como paciente". Ningun humano
# agendando necesita mas de 10 consultas por minuto, y 40 permitian barrer RUTs
# (que son secuenciales y con digito verificador calculable) mucho mas rapido.
@app.route('/api/agenda/paciente', methods=['GET'])
@rate_limit('10 per minute')
def agenda_paciente():
    """Valida el RUT y lo cruza con DentiDesk. Devuelve si existe + datos precargados."""
    rut = request.args.get('rut', '')
    if not scheduling.rut_valido(rut):
        return jsonify({'ok': False, 'error': 'RUT invalido'}), 400
    if _tope_ruts_excedido(rut):
        return _respuesta_tope_ruts()
    info = dentidesk.buscar_paciente(rut)

    # Menu filtrado (paciente_estado): solo la CATEGORIA y las KEYS de motivos
    # permitidos van al frontend -- nunca fecha de cita ni motivo textual (este
    # endpoint es publico). Best-effort: si clasificar() revienta, el paciente
    # no debe quedar bloqueado del wizard -- se cae a menu completo (None).
    motivos_permitidos = None
    try:
        clasif = paciente_estado.clasificar(rut)
        motivos_permitidos = clasif.get('motivos_permitidos')
    except Exception as e:
        app.logger.warning('paciente_estado.clasificar fallo (RUT ...%s): %s',
                           scheduling.limpiar_rut(rut)[-4:], e)

    # Ruta PUBLICA (auditoria 2026-11-10): a quien escribe un RUT solo se le
    # muestra lo justo para reconocerse -- primer nombre + inicial del apellido.
    # El nombre completo NO sale: al reservar, el servidor usa el de la ficha.
    # Tampoco sale la etapa de tratamiento (estado_categoria): es dato de salud y
    # el frontend no la necesita (el menu ya llega filtrado en motivos_permitidos).
    datos = dict(info.get('datos') or {})
    if info.get('existe'):
        datos['nombres'], datos['apellidos'] = _nombre_publico(
            datos.get('nombres'), datos.get('apellidos'))

    return jsonify({'ok': True, 'rut': scheduling.formatear_rut(rut),
                    'existe': info['existe'], 'datos': datos,
                    'motivos_permitidos': motivos_permitidos})


def _limpiar_nombre(v):
    """Nombre escrito por el publico: sin caracteres de control ni de HTML, sin
    espacios repetidos y con largo acotado. Termina en DentiDesk, en correos a
    recepcion y de vuelta en pantalla, asi que se sanea al entrar."""
    s = re.sub(r'[\x00-\x1f\x7f<>"`{}\\]+', ' ', str(v or ''))
    return re.sub(r'\s+', ' ', s).strip()[:80]


def _nombre_publico(nombres, apellidos):
    """'María José', 'Pérez Soto' -> ('María', 'P.'). Suficiente para que el
    paciente se reconozca, insuficiente para identificar a un tercero por su RUT."""
    primer = ((nombres or '').split() or [''])[0]
    ap = (apellidos or '').strip()
    return primer, (ap[0].upper() + '.' if ap else '')

import threading as _threading

# Cache de slots libres por (doctor, fecha) -- NO por motivo. Una sola llamada
# getAvailableHours (con el motivo mas corto como referencia) define los bloques
# de 15 min libres del doctor ese dia; las horas de CADA motivo se derivan
# localmente por duracion (dentidesk.horas_que_caben, validado contra DentiDesk).
# Asi, cambiar de motivo o de doctor no vuelve a preguntar a DentiDesk.
# Estrategia "stale-while-revalidate": si el cache esta algo viejo (> TTL) pero no
# demasiado (< MAX_STALE), se devuelve al instante y se refresca en segundo plano.
# Ademas _loop_calentador() lo mantiene tibio, y cada reserva lo refresca.
# (La reserva SIEMPRE valida contra datos frescos, no contra este cache.)
_SLOTS_CACHE = {}
_SLOTS_TTL = 300          # 5 min: las horas a futuro cambian lento
_SLOTS_MAX_STALE = 1800   # 30 min: mas alla de esto NO servir viejo (traer sincrono)
_SLOTS_INFLIGHT = set()
_SLOTS_LOCK = _threading.Lock()

# Límite GLOBAL de consultas simultáneas a DentiDesk. Sin esto, varios pacientes
# (o la precarga) disparan decenas de llamadas a la vez y la instancia 0.5 CPU +
# DentiDesk se saturan: cada request frío salta de ~6s a ~16s. Con el tope, las
# llamadas se ordenan y ninguna se ahoga.
_DENTI_SEM = _threading.BoundedSemaphore(10)

def _slots15_dia(doctor, d, cfg, force=False):
    """Bloques de 15 min libres del doctor ese dia, cacheados (SWR)."""
    import time as _t
    key = (doctor, d.isoformat())
    hit = _SLOTS_CACHE.get(key)
    if not force and hit and (_t.time() - hit[0]) < _SLOTS_MAX_STALE:
        if (_t.time() - hit[0]) >= _SLOTS_TTL:
            with _SLOTS_LOCK:
                if key not in _SLOTS_INFLIGHT:
                    _SLOTS_INFLIGHT.add(key)
                    def job():
                        try:
                            _slots15_dia(doctor, d, cfg, force=True)
                        except Exception:
                            pass
                        finally:
                            _SLOTS_INFLIGHT.discard(key)
                    _threading.Thread(target=job, daemon=True).start()
        return hit[1]
    with _DENTI_SEM:
        slots = dentidesk.bloques_libres_15(cfg, doctor, d)
    _SLOTS_CACHE[key] = (_t.time(), slots)
    return slots

def _horas_de_dia(doctor, motivo, d, cfg):
    """Horas ofrecibles para (doctor, motivo, dia): slots cacheados del doctor
    + derivacion local por duracion + reglas locales (ocupacion, anticipacion)."""
    if not cfg['dentidesk']['enabled']:
        # Modo demo: grilla simulada, sin cache.
        libres, ocupados = dentidesk.disponibilidad_real(doctor, d, motivo, cfg)
        return scheduling.horas_disponibles(doctor, d, motivo, libres, ocupados, cfg)
    libres15 = _slots15_dia(doctor, d, cfg)
    libres = dentidesk.horas_que_caben(libres15, cfg['motivos'][motivo]['duracion_min'])
    with _DENTI_SEM:
        ocupados = dentidesk.bloques_ocupados(cfg, doctor, d)
    return scheduling.horas_disponibles(doctor, d, motivo, libres, ocupados, cfg)

def _horas_de_dia_libre(doctor, duracion_min, d, cfg):
    """Como _horas_de_dia(), pero por DURACION en vez de motivo_key -- la usa
    el reagendamiento, donde el motivo original de la cita puede no estar en
    la lista de motivos agendables online (ver dentidesk.id_reason_por_label)."""
    if not cfg['dentidesk']['enabled']:
        # Modo demo: misma grilla/hash que dentidesk.disponibilidad_real() en
        # modo mock, pero sin necesitar un motivo_key real.
        manana = [f'{h:02d}:{m:02d}' for h in range(9, 13) for m in (0, 15, 30, 45)]
        tarde  = [f'{h:02d}:{m:02d}' for h in range(15, 19) for m in (0, 15, 30, 45)]
        worked = manana + tarde
        ocupados = {h for h in worked if dentidesk._hash01(doctor, d.isoformat(), h, 'real') < 0.25}
        libres = {h for h in worked if h not in ocupados}
        return scheduling.horas_disponibles_libre(doctor, d, libres, ocupados, cfg)
    libres15 = _slots15_dia(doctor, d, cfg)
    libres = dentidesk.horas_que_caben(libres15, duracion_min)
    with _DENTI_SEM:
        ocupados = dentidesk.bloques_ocupados(cfg, doctor, d)
    return scheduling.horas_disponibles_libre(doctor, d, libres, ocupados, cfg)

def _refrescar_dia_reservado(doctor, d, cfg):
    """Tras crear una cita, refresca en segundo plano los slots del doctor y la
    agenda de ese dia -- la hora recien tomada desaparece al instante para el
    siguiente paciente, sin esperar el TTL ni el calentador."""
    if not cfg['dentidesk']['enabled']:
        return
    def job():
        try:
            dentidesk._get_agenda_day(cfg, d, force=True)
            _slots15_dia(doctor, d, cfg, force=True)
        except Exception:
            pass
    _threading.Thread(target=job, daemon=True).start()

@app.route('/api/agenda/disponibilidad', methods=['GET'])
@rate_limit('30 per minute')
def agenda_disponibilidad():
    """Horas disponibles para (doctor, motivo) en los proximos dias habiles.
    Consulta los dias en paralelo (cada dia es una llamada a DentiDesk)."""
    from concurrent.futures import ThreadPoolExecutor

    doctor = request.args.get('doctor')
    motivo = request.args.get('motivo')
    cfg = scheduling.load_config()
    if doctor not in cfg['doctores'] or motivo not in cfg['motivos']:
        return jsonify({'ok': False, 'error': 'Parametros invalidos'}), 400

    hoy = fechas.hoy_chile()
    todos = scheduling.dias_habiles_ventana(hoy, cfg)
    # Paginacion: se cargan de a PAGE dias habiles (evita decenas de llamadas
    # a DentiDesk de una sola vez). Pagina chica = carga inicial mas rapida; el
    # frontend pide mas con 'offset'.
    #
    # min_dias (opcional): el servidor sigue escaneando lotes EN PARALELO hasta
    # juntar al menos ese numero de dias CON horas (o agotar la ventana / el tope
    # por request). Antes esto lo hacia el frontend pidiendo pagina tras pagina
    # en SERIE (cada pagina fria = 2-3s contra DentiDesk): con doctores de pocos
    # dias disponibles eso sumaba 6-12s para ver las horas (mediana real medida:
    # 7.5s). Resolverlo en una sola request evita los ping-pong cliente-servidor.
    PAGE = 6
    MAX_DIAS_REQ = 30   # tope de dias escaneados por request (protege a DentiDesk)
    offset = arg_int('offset', 0, minimo=0)
    min_dias = arg_int('min_dias', 0, minimo=0, maximo=10)

    def trabajo(d):
        try:
            return d, _horas_de_dia(doctor, motivo, d, cfg)
        except Exception:
            return d, []

    dias = []
    idx = offset
    escaneados = 0
    while idx < len(todos) and escaneados < MAX_DIAS_REQ:
        lote = todos[idx:idx + PAGE]
        with ThreadPoolExecutor(max_workers=8) as pool:
            for d, horas in sorted(pool.map(trabajo, lote), key=lambda x: x[0]):
                if horas:
                    dias.append({'fecha': d.isoformat(), 'legible': _fecha_legible(d), 'horas': horas})
        idx += len(lote)
        escaneados += len(lote)
        if len(dias) >= (min_dias or 1):
            break
        if not min_dias:
            break   # sin min_dias: comportamiento clasico de UNA pagina
    return jsonify({'ok': True, 'dias': dias,
                    'offset_siguiente': idx,
                    'hay_mas': idx < len(todos)})

# Estados que indican que la cita YA no esta vigente (no se puede reagendar de
# nuevo desde el mismo link -- ya fue cancelada, reagendada o atendida).
_ESTADOS_NO_REAGENDABLES = ('cancel', 'reagend', 're-agend', 'atendid', 'no seguir')

@app.route('/api/agenda/reagendar-info', methods=['GET'])
@rate_limit('30 per minute')
def agenda_reagendar_info():
    """Datos de la cita ORIGINAL para precargar el flujo de reagendar (doctor +
    motivo, de solo lectura -- el paciente no puede cambiarlos). id_agenda +
    fecha vienen del link que manda el webhook de WhatsApp (#reagendar=<id>&
    fecha=<fecha>): DentiDesk no tiene 'buscar por id', hay que saber el dia."""
    id_agenda = (request.args.get('id_agenda') or '').strip()
    fecha_str = (request.args.get('fecha') or '').strip()
    if not id_agenda or not fecha_str:
        log.warning('reagendar-info: faltan parametros (id_agenda=%s fecha=%s)',
                    bool(id_agenda), bool(fecha_str))
        return jsonify({'ok': False, 'error': 'Parametros invalidos', 'codigo': 'sin_parametros'}), 400
    try:
        fecha = datetime.strptime(fecha_str, '%Y-%m-%d').date()
    except ValueError:
        log.warning('reagendar-info: fecha invalida id_agenda=%s fecha=%r', id_agenda, fecha_str)
        return jsonify({'ok': False, 'error': 'Fecha invalida', 'codigo': 'fecha_invalida'}), 400

    cfg = scheduling.load_config()
    if not cfg['dentidesk']['enabled']:
        log.warning('reagendar-info: modo demo (DentiDesk deshabilitado) id_agenda=%s', id_agenda)
        return jsonify({'ok': False, 'error': 'Modo demo: sin datos reales de DentiDesk', 'codigo': 'modo_demo'}), 400

    # Todo lo que sigue habla con DentiDesk (o depende de datos que trajo esa
    # llamada) -- si revienta (timeout, JSON invalido, etc.) el paciente debe
    # recibir JSON parseable con un mensaje amable, no la pagina HTML de error
    # 500 de Flask (que el frontend no puede leer).
    try:
        c = dentidesk.info_cita(cfg, id_agenda, fecha)
        if not c:
            log.warning('reagendar-info: cita no encontrada id_agenda=%s fecha=%s', id_agenda, fecha)
            return jsonify({'ok': False, 'error': 'No encontramos esa cita. Escríbenos por WhatsApp y te ayudamos.', 'codigo': 'cita_no_encontrada'}), 404
        estado_txt = (c.get('Status') or '').lower()
        if any(s in estado_txt for s in _ESTADOS_NO_REAGENDABLES):
            log.warning('reagendar-info: cita no vigente id_agenda=%s fecha=%s estado=%r', id_agenda, fecha, estado_txt)
            return jsonify({'ok': False, 'error': 'Esta cita ya no está vigente.', 'codigo': 'cita_no_vigente'}), 409

        doctor_nombre = (c.get('ProfessionalName') or '').strip()
        doctor_key = dentidesk.doc_key_por_nombre(cfg, doctor_nombre)
        motivo_label = (c.get('Reason') or '').strip()
        duracion_min = int(c.get('duration') or 30)
        if not doctor_key:
            log.warning('reagendar-info: doctor no resuelto id_agenda=%s fecha=%s', id_agenda, fecha)
            return jsonify({'ok': False, 'error': 'No pudimos identificar al profesional de esta cita. Escríbenos por WhatsApp.', 'codigo': 'doctor_no_resuelto'}), 409
        id_reason = dentidesk.id_reason_por_label(cfg, doctor_key, motivo_label)
        if not id_reason:
            log.warning('reagendar-info: motivo no resuelto id_agenda=%s fecha=%s doctor=%s motivo=%r',
                        id_agenda, fecha, doctor_key, motivo_label)
            return jsonify({'ok': False, 'error': 'No pudimos reagendar automáticamente este motivo. Escríbenos por WhatsApp y te ayudamos.', 'codigo': 'motivo_no_resuelto'}), 409

        doctors = read_doctor_data()
        info = doctors.get(doctor_key, {})
        hora_actual = (c.get('time') or '')[:5]
        # Regla de almuerzo: una cita de mañana larga (ortodoncia, 60+ min) debe
        # mantenerse en la mañana al reagendar (ver scheduling.restriccion_manana_reagenda).
        solo_manana = scheduling.restriccion_manana_reagenda(cfg, doctor_key, hora_actual, duracion_min)
        # Citas que dependen de un aparato o estudio: no se adelantan online.
        solo_despues = scheduling.solo_despues_reagenda(cfg, motivo_label)
    except Exception:
        log.error('reagendar-info: error consultando DentiDesk id_agenda=%s fecha=%s', id_agenda, fecha, exc_info=True)
        return jsonify({'ok': False, 'error': 'Tuvimos un problema técnico momentáneo. Por favor intenta de nuevo en unos minutos.', 'codigo': 'error_dentidesk'}), 502

    return jsonify({
        'ok': True, 'id_agenda': id_agenda,
        'doctor': doctor_key, 'doctor_nombre': info.get('name', doctor_nombre),
        'doctor_foto': info.get('photo', ''),
        'motivo_label': motivo_label, 'duracion_min': duracion_min,
        'fecha_actual': fecha.isoformat(), 'hora_actual': hora_actual,
        'solo_manana': solo_manana, 'solo_despues': solo_despues,
    })

@app.route('/api/agenda/disponibilidad-reagendar', methods=['GET'])
@rate_limit('30 per minute')
def agenda_disponibilidad_reagendar():
    """Igual que /api/agenda/disponibilidad, pero por DURACION (no motivo) --
    la usa el flujo de reagendar, que preserva el motivo original de la cita
    (puede no estar en la lista de motivos agendables online)."""
    from concurrent.futures import ThreadPoolExecutor

    doctor = request.args.get('doctor')
    cfg = scheduling.load_config()
    if doctor not in cfg['doctores']:
        return jsonify({'ok': False, 'error': 'Parametros invalidos'}), 400
    try:
        duracion_min = int(request.args.get('duracion', 0))
    except (TypeError, ValueError):
        duracion_min = 0
    if duracion_min <= 0:
        return jsonify({'ok': False, 'error': 'Parametros invalidos'}), 400

    # solo_am: regla de almuerzo (cita de mañana larga de ortodoncia debe
    # mantenerse en la mañana). El frontend lo pasa segun reagendar-info.
    solo_am = str(request.args.get('solo_am', '')).strip() in ('1', 'true', 'yes', 'on')
    corte = cfg['horario'].get('corte_pm', '14:00')

    # despues_de (YYYY-MM-DDTHH:MM): la cita no se puede adelantar, solo mostrar
    # horas posteriores a la original. Es para no ofrecer lo que se va a rechazar:
    # la regla la hace cumplir reservar-reagenda.
    despues_de = None
    if request.args.get('despues_de'):
        try:
            despues_de = datetime.strptime(request.args['despues_de'], '%Y-%m-%dT%H:%M')
        except ValueError:
            return jsonify({'ok': False, 'error': 'Parametros invalidos'}), 400

    hoy = fechas.hoy_chile()
    todos = scheduling.dias_habiles_ventana(hoy, cfg)
    if despues_de:
        todos = [d for d in todos if d >= despues_de.date()]
    PAGE = 6
    MAX_DIAS_REQ = 30
    offset = arg_int('offset', 0, minimo=0)
    min_dias = arg_int('min_dias', 0, minimo=0, maximo=10)

    def trabajo(d):
        try:
            horas = _horas_de_dia_libre(doctor, duracion_min, d, cfg)
            if solo_am:
                horas = [h for h in horas if h < corte]
            if despues_de:
                horas = [h for h in horas if scheduling.es_posterior(
                    d, h, despues_de.date(), despues_de.strftime('%H:%M'))]
            return d, horas
        except Exception:
            return d, []

    dias = []
    idx = offset
    escaneados = 0
    while idx < len(todos) and escaneados < MAX_DIAS_REQ:
        lote = todos[idx:idx + PAGE]
        with ThreadPoolExecutor(max_workers=8) as pool:
            for d, horas in sorted(pool.map(trabajo, lote), key=lambda x: x[0]):
                if horas:
                    dias.append({'fecha': d.isoformat(), 'legible': _fecha_legible(d), 'horas': horas})
        idx += len(lote)
        escaneados += len(lote)
        if len(dias) >= (min_dias or 1):
            break
        if not min_dias:
            break
    return jsonify({'ok': True, 'dias': dias,
                    'offset_siguiente': idx,
                    'hay_mas': idx < len(todos)})

def _sugerir_motivos_similares(cfg, label_normalizado, n=5, cutoff=0.4):
    """Cuando un motivo NO resuelve a un IdReason (dentidesk.id_reason_por_label
    devolvio None), compara `label_normalizado` (ya pasado por
    dentidesk._norm_motivo) contra TODA la tabla de motivos conocidos --
    cfg['motivos_id_reason_extra'] (saltando las claves '_comment*') mas los
    labels de cfg['motivos'] -- y devuelve las entradas mas parecidas con su
    IdReason. Compara sobre las formas NORMALIZADAS (para que una tilde o
    mayuscula no arruine el parecido) pero devuelve los nombres ORIGINALES, que
    son los que hay que copiar a scheduling_config.json."""
    candidatos = []  # [(label_original, id_reason)]
    for k, v in (cfg.get('motivos_id_reason_extra') or {}).items():
        if k.startswith('_'):
            continue
        candidatos.append((k, v))
    for k, v in (cfg.get('motivos') or {}).items():
        if k.startswith('_') or not isinstance(v, dict):
            continue
        label = v.get('label')
        if label and v.get('id_reason'):
            candidatos.append((label, v['id_reason']))

    if not label_normalizado or not candidatos:
        return []
    norm_a_candidatos = {}
    for label, id_reason in candidatos:
        norm_a_candidatos.setdefault(dentidesk._norm_motivo(label), []).append((label, id_reason))

    cercanos = difflib.get_close_matches(label_normalizado, norm_a_candidatos.keys(), n=n, cutoff=cutoff)
    out = []
    for norm in cercanos:
        for label, id_reason in norm_a_candidatos[norm]:
            out.append({'label': label, 'id_reason': id_reason})
    return out[:n]

@app.route('/api/agenda/diagnostico-reagenda', methods=['GET'])
@rate_limit('30 per minute')
def agenda_diagnostico_reagenda():
    """Diagnostico de un caso puntual de reagendar (ADMIN_TOKEN). A diferencia
    de /api/agenda/reagendar-info (que corta y devuelve en el PRIMER error),
    este recorre TODOS los pasos de la cadena y devuelve la traza completa --
    asi el dueno ve en 1 minuto donde se rompe, sin leer logs. Devuelve 200 con
    el informe salvo que falten parametros o falle el token.

    CERO datos personales en la respuesta ni en los logs: nada de nombre del
    paciente, RUT, telefono ni email -- solo id_agenda, fecha, estado de la
    cita, nombre del DOCTOR, label del motivo y duracion."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403

    id_agenda = (request.args.get('id_agenda') or '').strip()
    fecha_str = (request.args.get('fecha') or '').strip()
    if not id_agenda or not fecha_str:
        return jsonify({'ok': False, 'error': 'Parametros invalidos', 'codigo': 'sin_parametros'}), 400

    fecha = None
    try:
        fecha = datetime.strptime(fecha_str, '%Y-%m-%d').date()
    except ValueError:
        pass

    pasos = {'parametros': {'ok': fecha is not None, 'id_agenda': id_agenda,
                            'fecha': fecha_str, 'fecha_valida': fecha is not None}}

    cfg = scheduling.load_config()
    demo = not cfg['dentidesk']['enabled']
    pasos['modo'] = {'ok': not demo, 'dentidesk_enabled': not demo, 'demo': demo}

    cita = None
    if fecha is None:
        pasos['cita'] = {'ok': False, 'motivo': 'fecha invalida, no se puede consultar la agenda'}
    elif demo:
        pasos['cita'] = {'ok': False, 'motivo': 'modo demo (DentiDesk deshabilitado)'}
    else:
        try:
            citas_dia = dentidesk._get_agenda_day(cfg, fecha, force=True)
            cita = next((c for c in citas_dia if str(c.get('IdAgenda') or '') == id_agenda), None)
            pasos['cita'] = {'ok': cita is not None, 'citas_ese_dia': len(citas_dia)}
        except Exception as e:
            pasos['cita'] = {'ok': False, 'error': f'{type(e).__name__}: {e}'[:300]}

    if cita is None:
        sin_cita = 'sin cita que analizar (ver paso "cita")'
        pasos['estado'] = {'ok': False, 'motivo': sin_cita}
        pasos['doctor'] = {'ok': False, 'motivo': sin_cita}
        pasos['motivo'] = {'ok': False, 'motivo': sin_cita}
        pasos['duracion'] = {'ok': False, 'motivo': sin_cita}
    else:
        estado_txt = (cita.get('Status') or '').strip()
        match = next((s for s in _ESTADOS_NO_REAGENDABLES if s in estado_txt.lower()), None)
        pasos['estado'] = {'ok': match is None, 'estado': estado_txt,
                           'bloquea': match is not None, 'match': match}

        doctor_nombre = (cita.get('ProfessionalName') or '').strip()
        doctor_key = dentidesk.doc_key_por_nombre(cfg, doctor_nombre)
        pasos['doctor'] = {'ok': bool(doctor_key), 'professional_name': doctor_nombre,
                           'doctor_key': doctor_key}

        motivo_label = (cita.get('Reason') or '').strip()
        motivo_norm = dentidesk._norm_motivo(motivo_label)
        id_reason = dentidesk.id_reason_por_label(cfg, doctor_key, motivo_label)
        paso_motivo = {'ok': id_reason is not None, 'label': motivo_label,
                       'label_normalizado': motivo_norm, 'id_reason': id_reason}
        if id_reason is None:
            paso_motivo['sugerencias'] = _sugerir_motivos_similares(cfg, motivo_norm)
        pasos['motivo'] = paso_motivo

        try:
            duracion_min = int(cita.get('duration') or 0) or None
        except (TypeError, ValueError):
            duracion_min = None
        pasos['duracion'] = {'ok': duracion_min is not None, 'duracion_min': duracion_min}

    return jsonify({'ok': True, 'id_agenda': id_agenda, 'fecha': fecha_str, 'pasos': pasos})

@app.route('/api/agenda/diagnostico-motivos', methods=['GET'])
@rate_limit('10 per minute')
def agenda_diagnostico_motivos():
    """Barrido PROACTIVO (ADMIN_TOKEN): recorre los ultimos `dias` dias de
    agenda (default 5, tope 30) y lista los motivos (Reason) que NO resuelven a
    un IdReason -- para detectar un motivo nuevo o renombrado en DentiDesk
    ANTES de que un paciente choque con el en /api/agenda/reagendar-info.

    Para resolver el motivo hace falta saber el doctor: usa el doctor REAL de
    cada cita (dentidesk.doc_key_por_nombre sobre su ProfessionalName). Si el
    doctor no resuelve, esa cita se reporta APARTE (motivo con doctor
    desconocido) -- no se mezcla con los motivos sin resolver, porque sin
    doctor no se puede confirmar si el motivo de verdad falta en la tabla.

    CERO datos de pacientes en la respuesta: solo texto del motivo, conteo y el
    nombre del doctor (dato de personal de la clinica, no del paciente)."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403

    try:
        dias = int(request.args.get('dias', 5))
    except (TypeError, ValueError):
        dias = 5
    dias = max(1, min(30, dias))

    cfg = scheduling.load_config()
    if not cfg['dentidesk']['enabled']:
        return jsonify({'ok': False, 'error': 'Modo demo: sin datos reales de DentiDesk',
                        'codigo': 'modo_demo'}), 400

    hoy = fechas.hoy_chile()   # NUNCA date.today(): Render corre en UTC.
    no_resueltos = {}          # motivo -> citas
    doctor_desconocido = {}    # (profesional, motivo) -> citas
    citas_totales = 0
    dias_con_error = []

    for k in range(dias):
        d = hoy - timedelta(days=k)
        try:
            citas = dentidesk._get_agenda_day(cfg, d)
        except Exception:
            dias_con_error.append(d.isoformat())
            continue
        for c in citas:
            citas_totales += 1
            motivo = (c.get('Reason') or '').strip()
            if not motivo:
                continue
            profesional = (c.get('ProfessionalName') or '').strip()
            doctor_key = dentidesk.doc_key_por_nombre(cfg, profesional)
            if not doctor_key:
                clave = (profesional, motivo)
                doctor_desconocido[clave] = doctor_desconocido.get(clave, 0) + 1
                continue
            id_reason = dentidesk.id_reason_por_label(cfg, doctor_key, motivo)
            if id_reason is None:
                no_resueltos[motivo] = no_resueltos.get(motivo, 0) + 1

    return jsonify({
        'ok': True, 'dias': dias,
        'citas_escaneadas': citas_totales,
        'dias_con_error': dias_con_error,
        'motivos_no_resueltos': sorted(
            ({'motivo': m, 'citas': n} for m, n in no_resueltos.items()),
            key=lambda x: -x['citas']),
        'doctor_desconocido': sorted(
            ({'profesional': p, 'motivo': m, 'citas': n} for (p, m), n in doctor_desconocido.items()),
            key=lambda x: -x['citas']),
    })

def _check_admin_token():
    """Protege endpoints sensibles. En produccion se define ADMIN_TOKEN (env var);
    el llamador debe mandar el header 'X-Admin-Token'. Sin ADMIN_TOKEN configurado
    (desarrollo local) se permite.

    SEGURIDAD: solo se acepta por header, NO por ?token= en la URL — las URLs
    quedan en logs, historial y Referer, filtrando el token. Comparacion de
    tiempo constante (hmac.compare_digest) para evitar timing attacks."""
    # En Render, si ADMIN_TOKEN faltara, se RECHAZA (antes quedaba todo abierto).
    return secretos.token_ok('ADMIN_TOKEN', request.headers.get('X-Admin-Token'))

@app.route('/api/pacientes/actualizar', methods=['POST'])
def pacientes_actualizar():
    """Reconstruye la base de pacientes barriendo la agenda de DentiDesk (2x/dia)."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import pacientes
    cfg = scheduling.load_config()
    if not cfg['dentidesk']['enabled']:
        return jsonify({'ok': False, 'error': 'Modo demo: sin credenciales DentiDesk'}), 400
    data = request.json or {}
    res = pacientes.construir_desde_agenda(
        cfg,
        dias_atras=int(data.get('dias_atras', 180)),
        dias_adelante=int(data.get('dias_adelante', 120)),
    )
    return jsonify({'ok': True, **res})

@app.route('/api/pacientes/importar', methods=['POST'])
def pacientes_importar():
    """Siembra la base desde el Excel del panel DentiDesk (multipart 'file').
    Se usa UNA vez para sembrar produccion. Protegido por ADMIN_TOKEN."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import pacientes, tempfile
    f = request.files.get('file')
    if not f:
        return jsonify({'ok': False, 'error': 'Falta el archivo'}), 400
    reemplazar = str(request.form.get('reemplazar', '')).lower() in ('1', 'true', 'yes', 'on')
    with tempfile.NamedTemporaryFile(delete=False, suffix='.xlsx') as tmp:
        f.save(tmp.name)
        ruta = tmp.name
    try:
        res = pacientes.importar_export_excel(ruta, reemplazar=reemplazar)
    finally:
        try:
            os.remove(ruta)
        except OSError:
            pass
    return jsonify({'ok': True, **res})

@app.route('/api/pacientes/importar-cumpleanos', methods=['POST'])
def pacientes_importar_cumpleanos():
    """Agrega la FECHA DE NACIMIENTO a la base desde el export 'Listado de
    Cumpleanos' del panel DentiDesk (multipart 'file'). Protegido.

    ⚠️ Pese a la extension .xls, ese export NO es Excel: es una tabla HTML. Se
    guarda con sufijo .xls igual (el parser mira el contenido, no el nombre).

    Es idempotente: se puede volver a correr cada vez que la clinica re-exporte
    el listado para incorporar a los pacientes nuevos. Solo escribe
    fecha_nacimiento e id_paciente; nunca pisa email/telefono/genero/direccion."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import pacientes, tempfile
    f = request.files.get('file')
    if not f:
        return jsonify({'ok': False, 'error': 'Falta el archivo'}), 400
    crear = str(request.form.get('crear_nuevos', '1')).lower() in ('1', 'true', 'yes', 'on')
    with tempfile.NamedTemporaryFile(delete=False, suffix='.xls') as tmp:
        f.save(tmp.name)
        ruta = tmp.name
    try:
        res = pacientes.importar_cumpleanos(ruta, crear_nuevos=crear)
    except Exception as e:
        return jsonify({'ok': False, 'error': f'No se pudo leer el archivo: {e}'}), 400
    finally:
        try:
            os.remove(ruta)
        except OSError:
            pass
    # Si no se reconocio NINGUNA fila es que subieron otro archivo (p.ej. el
    # Excel de pacientes en vez del listado de cumpleanos). Devolver ok:true con
    # todo en cero se leeria como "importado" cuando no se importo nada.
    if not (res['nuevos'] or res['actualizados'] or res['duplicados_archivo']):
        return jsonify({'ok': False, 'error': 'No se reconocio ninguna fila con RUT y fecha '
                                              'de nacimiento. ¿Es el export "Listado de '
                                              'Cumpleaños" del panel DentiDesk?'}), 400
    return jsonify({'ok': True, **res})


@app.route('/api/fichas/sync', methods=['POST'])
def fichas_sync():
    """Lee la Ficha de Primera Consulta (Google Form) y suma sus datos de
    contacto a la base, rellenando solo lo que falte. Protegido. El scheduler la
    corre sola cada 12h; este endpoint es el boton "Sincronizar ahora" del panel."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import fichas
    if not fichas.habilitado():
        return jsonify({'ok': False, 'error': 'Ficha no configurada: falta FICHA_SHEET_ID '
                        'o el acceso de la cuenta de servicio al Google Sheet.'}), 400
    return jsonify(fichas.sincronizar())


@app.route('/api/fichas/estado', methods=['GET'])
def fichas_estado():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import fichas
    return jsonify({'ok': True, **fichas.estado()})


@app.route('/api/pacientes/listado', methods=['GET', 'POST'])
def pacientes_listado():
    """El "Listado de pacientes" de DentiDesk que manda la extension F2 una vez
    al dia (direccion, comuna, prevision... de TODOS los pacientes).
    GET  -> {hoy_ya}: si otro PC ya lo mando hoy, la extension no lo vuelve a leer.
    POST {filas: [...]} -> importa (misma regla que el Excel: no borra con vacio)."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import jsonstore
    import pacientes
    estado_path = Path(os.environ.get('PATIENT_INDEX_PATH', 'patient_index.json')
                       ).parent / 'listado_pacientes_estado.json'
    store = jsonstore.JsonStore(estado_path, default={})
    hoy = fechas.hoy_chile().isoformat()
    if request.method == 'GET':
        st = store.load() or {}
        return jsonify({'ok': True, 'hoy_ya': st.get('fecha') == hoy, 'ultima': st})
    filas = (request.json or {}).get('filas')
    if not isinstance(filas, list) or len(filas) < 100:
        # Un listado de menos de 100 pacientes es una lectura fallida (sesion
        # vencida, pagina de error), no la cartera de la clinica.
        return jsonify({'ok': False, 'error': 'listado vacio o incompleto'}), 400
    res = pacientes.importar_listado(filas[:20000])
    store.save({'fecha': hoy, 'cuando': fechas.ahora_chile().isoformat(timespec='seconds'),
                'filas': len(filas), **res})
    return jsonify({'ok': True, **res})


@app.route('/api/pacientes/reset', methods=['POST'])
def pacientes_reset():
    """Vacia la base de pacientes (para resembrar desde cero). Protegido."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import pacientes
    pacientes.vaciar()
    return jsonify({'ok': True, 'total': 0})

@app.route('/api/pacientes/genero/discordantes', methods=['GET'])
def pacientes_genero_discordantes():
    """Los pacientes cuyo sexo declarado contradice a un nombre que la base ve
    abrumadoramente de un solo sexo -- para ir a corregir esas fichas.

    ⚠️ A diferencia de /evaluacion, este SI devuelve RUT y nombre: sin eso no se
    puede abrir la ficha. Va con ADMIN_TOKEN y no se loguea.
    """
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import genero
    import pacientes as _pac
    items = genero.discordantes_detalle(_pac._load_index())
    return jsonify({'ok': True, 'total': len(items), 'items': items})


@app.route('/api/pacientes/genero/evaluacion', methods=['GET'])
def pacientes_genero_evaluacion():
    """Que tan bien funciona la regla nombre->sexo sobre la base real.

    Cada paciente se evalua con una tabla que no incluye su propio voto, asi
    que el numero no esta inflado. Devuelve SOLO agregados y nombres de pila
    (nunca RUT ni fichas): es para calibrar la regla, no para mirar pacientes.
    """
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import genero
    import pacientes as _pac
    registros = list(_pac._load_index().values())

    # Umbral y minimo por query string para poder CALIBRAR la regla contra los
    # datos reales sin un deploy por cada intento. Solo afectan a esta medicion:
    # se restauran antes de salir.
    orig = (genero.UMBRAL, genero.MIN_CASOS)
    try:
        genero.UMBRAL = float(request.args.get('umbral', genero.UMBRAL))
        genero.MIN_CASOS = int(request.args.get('min_casos', genero.MIN_CASOS))
        out = {'ok': True,
               'total_base': len(registros),
               'con_sexo_declarado': sum(1 for r in registros
                                         if (r or {}).get('genero') in ('M', 'F')),
               'evaluacion': genero.evaluar(registros),
               'ambiguos': genero.ambiguos(registros)[:40],
               'discordantes': genero.discordantes(registros),
               'umbral': genero.UMBRAL, 'min_casos': genero.MIN_CASOS}
    except (TypeError, ValueError):
        return jsonify({'ok': False, 'error': 'umbral o min_casos invalidos'}), 400
    finally:
        genero.UMBRAL, genero.MIN_CASOS = orig
    return jsonify(out)


@app.route('/api/pacientes/estado', methods=['GET'])
def pacientes_estado():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import pacientes
    return jsonify({'ok': True, 'total': pacientes.total(),
                    'fecha_nacimiento': pacientes.cobertura_fecha_nacimiento()})

def _verificar_turnstile(token):
    """Valida el token de Cloudflare Turnstile contra siteverify.
    Si no hay TURNSTILE_SECRET configurado, devuelve True (captcha desactivado)."""
    secret = os.environ.get('TURNSTILE_SECRET', '').strip()
    if not secret:
        return True  # captcha no configurado aun -> no bloquear
    if not token:
        return False
    try:
        import requests
        r = requests.post('https://challenges.cloudflare.com/turnstile/v0/siteverify',
                          data={'secret': secret, 'response': token,
                                'remoteip': request.headers.get('CF-Connecting-IP', '')},
                          timeout=10)
        return bool((r.json() or {}).get('success'))
    except Exception:
        return False  # ante error de verificacion, mejor rechazar

@app.route('/api/agenda/reservar', methods=['POST'])
@rate_limit('10 per minute')
def agenda_reservar():
    """Crea la cita en DentiDesk y dispara la confirmacion (WhatsApp / email)."""
    data = request.json or {}
    cfg = scheduling.load_config()

    # Reserva vía link pre-cargado (F2 -> paciente, ver link_agenda.py): si el
    # body trae 'link_token', el RUT/doctor/motivo se resuelven SERVER-SIDE
    # desde el token e IGNORAN lo que venga en el body para esos tres campos
    # -- el body lo arma el navegador del paciente (no confiable), el token lo
    # genero la secretaria desde la ficha abierta (fuente de verdad). Se
    # sobreescribe 'data' (una copia, para no mutar lo que mando el cliente) y
    # el resto del handler sigue igual, pasando por las MISMAS validaciones
    # (doctor/motivo/rut) que una reserva normal -- no se saltan a proposito.
    link_token = str(data.get('link_token') or '').strip()
    if link_token:
        resuelto_link = link_agenda.resolver(link_token)
        if not resuelto_link.get('ok'):
            motivo_falla = resuelto_link.get('motivo', 'no_existe')
            return jsonify({'ok': False, 'motivo': motivo_falla,
                            'error': _LINK_AGENDA_SIN_SERVIR.get(
                                motivo_falla, _LINK_AGENDA_SIN_SERVIR['no_existe'])}), 409
        data = dict(data)
        data['rut'] = resuelto_link['rut']
        data['doctor'] = resuelto_link['doctor']
        data['motivo'] = resuelto_link['motivo']

    # Reagendar NO pasa por aqui: va SIEMPRE por /api/agenda/reservar-reagenda,
    # que preserva el motivo/doctor EXACTOS de la cita vieja. Este endpoint
    # (wizard libre) dejaba elegir cualquier motivo -> un reagendamiento
    # terminaba con un tipo de cita distinto (bug real: "Imp essix" quedo como
    # "Control Fijo"). Se rechaza aunque llegue de un navegador con JS viejo
    # cacheado, para cortar el bug de raiz sin esperar a que refresque.
    if str(data.get('reagenda_id_agenda') or '').strip():
        return jsonify({'ok': False, 'reagenda_bloqueada': True,
                        'error': 'Para reagendar esta hora, escríbenos por WhatsApp y te ayudamos.'}), 409

    # Captcha Cloudflare Turnstile (anti-bot). Solo se valida si esta configurado
    # el secreto en el entorno; si no, se omite (no rompe antes de activarlo).
    if not _verificar_turnstile(data.get('captcha_token', '')):
        return jsonify({'ok': False, 'error': 'Verificación de seguridad fallida. Recarga e intenta de nuevo.'}), 403

    doctor = data.get('doctor'); motivo = data.get('motivo')
    if doctor not in cfg['doctores'] or motivo not in cfg['motivos']:
        return jsonify({'ok': False, 'error': 'Parametros invalidos'}), 400
    # Los motivos compuestos (Estudio Integral) se reservan por su propio
    # endpoint; este solo acepta motivos con IdReason real de DentiDesk.
    if cfg['motivos'][motivo].get('compuesto') or not cfg['motivos'][motivo].get('id_reason'):
        return jsonify({'ok': False, 'error': 'Este motivo se agenda por un flujo especial'}), 400
    # 'solo_link' (instalaciones: 1-2 horas de sillon): solo con el link que
    # genero la secretaria desde el F2. 'solo_filtrado' ya lo esconde del menu
    # de la web, pero eso es solo el frontend -- sin esta guarda, una peticion
    # armada a mano podia bloquear 2 horas de agenda.
    if cfg['motivos'][motivo].get('solo_link') and not link_token:
        return jsonify({'ok': False, 'error': 'Este motivo solo se agenda con el link que te envió la clínica.'}), 403
    try:
        fecha = datetime.strptime(data['fecha'], '%Y-%m-%d').date()
    except (KeyError, ValueError):
        return jsonify({'ok': False, 'error': 'Fecha invalida'}), 400
    hora = data.get('hora', '')
    motivo_cfg = cfg['motivos'][motivo]

    # Validar RUT en backend (defensa: el frontend ya valida)
    rut = data.get('rut', '')
    if not scheduling.rut_valido(rut):
        return jsonify({'ok': False, 'error': 'RUT invalido'}), 400

    # Email es OBLIGATORIO para DentiDesk (createAgenda lo exige).
    # DEDUP: DentiDesk reconoce al paciente solo si RUT + email coinciden con su
    # ficha. Si el RUT esta en nuestra base local, usamos SU email registrado
    # (no el que escriba) para que NO se duplique la ficha.
    import pacientes
    # Con link_token el paciente NUNCA escribe email/nombre (el wizard se salta
    # esos pasos): sus datos salen siempre de la ficha, tambien en modo mock
    # -- si no, la reserva por link moriria en la validacion de abajo.
    rec = pacientes.lookup(rut) if (cfg['dentidesk']['enabled'] or link_token) else None
    if rec and rec.get('email'):
        email = rec['email']
    else:
        email = (data.get('email') or '').strip()
    if '@' not in email or '.' not in email:
        # Por link no hay campo de email que corregir (nunca se le pidio): se
        # deriva a WhatsApp en vez de dejarlo frente a un error sin salida.
        if link_token:
            return jsonify({'ok': False, 'error': 'No pudimos completar tu reserva con este link. '
                                                  'Escríbenos por WhatsApp y te agendamos al tiro.'}), 409
        return jsonify({'ok': False, 'error': 'El email es obligatorio'}), 400

    # Revalidar en backend: ventana (max 60 dias) + anticipacion + disponibilidad
    if not scheduling.dentro_de_ventana(fecha, cfg):
        return jsonify({'ok': False, 'error': 'No se puede agendar con mas de 60 dias de anticipacion'}), 409
    if not scheduling.cumple_anticipacion(fecha, hora, motivo_cfg, cfg):
        return jsonify({'ok': False, 'error': 'La hora no cumple la anticipacion minima'}), 409
    libres_d, ocupados_d = dentidesk.disponibilidad_real(doctor, fecha, motivo, cfg)
    if hora not in scheduling.horas_disponibles(doctor, fecha, motivo, libres_d, ocupados_d, cfg):
        return jsonify({'ok': False, 'error': 'La hora ya no esta disponible'}), 409

    # Nombres/apellidos vienen separados; si no, se parte 'nombre'
    nombre = _limpiar_nombre(data.get('nombres'))
    apellido = _limpiar_nombre(data.get('apellidos'))
    if not nombre:
        partes = _limpiar_nombre(data.get('nombre')).split(' ', 1)
        nombre, apellido = partes[0], (partes[1] if len(partes) > 1 else '')

    # Telefono: si reconocimos al paciente, usamos el suyo registrado
    telefono = (rec.get('telefono') if rec else '') or data.get('telefono', '')
    # Nombre/apellido: si hay ficha, mandan SIEMPRE los de la base. El frontend
    # solo conoce el nombre recortado ("María P.", ver _nombre_publico), y un
    # nombre escrito por el publico no debe pisar el de un paciente existente.
    if rec and rec.get('nombres'):
        nombre, apellido = rec.get('nombres', ''), rec.get('apellidos', '')

    # Si es un reagendamiento (fallback por este endpoint) PARA EL DIA SIGUIENTE
    # habil, la cita nueva nace "Confirmado por WhatsApp" (32180): el paciente
    # viene interactuando por WhatsApp. Solo aplica a reagenda; una reserva
    # normal para mañana sigue naciendo "No confirmado".
    _reag_id = ''.join(c for c in str(data.get('reagenda_id_agenda') or '') if c.isdigit())
    # La cita vieja solo se marca "Re-agendado" si es del MISMO paciente. Si no
    # se puede comprobar, esto pasa a ser una reserva nueva comun y corriente.
    if _reag_id and not _reagenda_es_del_paciente(cfg, _reag_id, data.get('reagenda_fecha'), rut):
        log.warning('reservar: reagenda_id_agenda=%s no verificable para ese RUT; se trata como hora nueva', _reag_id)
        _reag_id = ''
    id_status_nueva = None
    if _reag_id and scheduling.es_dia_siguiente_habil(fecha):
        id_status_nueva = cfg['dentidesk'].get('id_status_confirmado_whatsapp')

    res = dentidesk.crear_cita(
        doc_id=doctor, motivo_key=motivo, id_status=id_status_nueva,
        target_date=fecha, hora=hora,
        nombre=nombre, apellido=apellido,
        email=email, telefono=telefono,
        rut=scheduling.limpiar_rut(rut), cfg=cfg,
    )
    if not res.get('ok'):
        return jsonify({'ok': False, 'error': 'No se pudo crear la cita'}), 502
    # La hora recien tomada debe desaparecer al instante para quien este mirando.
    _refrescar_dia_reservado(doctor, fecha, cfg)
    _anotar_aceptacion(rut, data, res.get('id_cita'))

    # Registrar esta cita online como "ya confirmada" para que el barrido de
    # confirmaciones (citas presenciales/telefono) no le reenvie el correo.
    # ⚠️ Si esto falla en silencio, el paciente recibe la confirmacion DOS veces
    # (aca y en el siguiente ciclo del barrido) y nadie se entera. Loguear.
    try:
        import confirmaciones
        confirmaciones.marcar_enviada(res.get('id_cita'))
    except Exception as e:
        app.logger.error('No se pudo marcar la cita %s como confirmada (el barrido '
                         'podria reenviarla): %s', res.get('id_cita'), e)

    # Anticipa el estado clinico del paciente sin esperar al barrido de mañana
    # (paciente_estado.registrar_reserva_online). Best-effort: la cita YA quedo
    # hecha en DentiDesk arriba, un fallo aca NO debe romper la reserva.
    try:
        paciente_estado.registrar_reserva_online(rut, motivo)
    except Exception as e:
        app.logger.error('No se pudo registrar estado del paciente %s (motivo %s): %s',
                         _rut_log(rut), motivo, e)

    # Si la reserva vino por link pre-cargado, sellarlo como usado -- de un
    # solo uso, igual que el resto de tokens del proyecto. Best-effort: la
    # cita YA quedo hecha arriba, un fallo aca no debe romper la reserva.
    if link_token:
        try:
            link_agenda.marcar_usado(link_token)
        except Exception as e:
            app.logger.error('No se pudo marcar usado el link de agenda ...%s: %s', link_token[-4:], e)

    doctors = read_doctor_data()
    doctor_nombre = doctors.get(doctor, {}).get('name', doctor.title())

    # Registrar el agendamiento para estadisticas. Incluye el nombre del paciente
    # (a pedido del usuario, para verlo en el panel -> Ultimas reservas).
    try:
        import stats
        stats.registrar({
            'fecha': fecha.isoformat(), 'hora': hora,
            'paciente_nombre': f"{nombre} {apellido}".strip(),
            'doctor': doctor, 'doctor_nombre': doctor_nombre,
            'motivo': motivo, 'motivo_label': motivo_cfg['label'],
            'especialidad': cfg['especialidades'].get(motivo_cfg.get('especialidad', ''), {}).get('label', motivo_cfg.get('especialidad', '')),
            'paciente_conocido': bool(rec),
        })
    except Exception:
        pass

    # "No soy yo": el paciente está en la BD pero dice que esos datos no son suyos.
    #   DentiDesk recibe el email registrado (dedup); la confirmacion va al email nuevo.
    # "Completar datos": el paciente está en la BD pero SIN email en ficha (antiguo);
    #   aporta su contacto -> se agenda con su RUT y se avisa a recepción para
    #   actualizar la ficha (y así evitar duplicados en futuras reservas).
    es_no_soy_yo    = bool(data.get('es_no_soy_yo')) and rec is not None
    es_completar    = bool(data.get('es_completar_datos')) and rec is not None and not es_no_soy_yo
    email_nuevo     = (data.get('email_nuevo') or data.get('email') or '').strip()
    telefono_nuevo  = (data.get('telefono_nuevo') or data.get('telefono') or '').strip()
    email_notif     = email_nuevo if ((es_no_soy_yo or es_completar) and '@' in email_nuevo) else email

    # Reagendamiento: si la reserva vino por el link de "Reagendar" de un
    # recordatorio (#reagendar=<id> -> reagenda_id_agenda), marcamos la cita
    # VIEJA como "Re-agendado" en DentiDesk ahora que la nueva ya quedó creada.
    # (updateAgenda solo cambia el estado -- no se puede mover ni acortar la
    # cita vieja por la API; ver dentidesk.actualizar_estado_cita.)
    # Solo dígitos (viene del hash de un link nuestro). Si falla el update, se
    # loguea pero NO se rompe la reserva nueva (que sí quedó hecha).
    reagenda_id = _reag_id          # ya verificado arriba contra el RUT de la cita
    es_reagenda = bool(reagenda_id)
    if es_reagenda:
        id_status_reag = cfg['dentidesk'].get('id_status_reagendada')
        if id_status_reag:
            try:
                dentidesk.actualizar_estado_cita(reagenda_id, id_status_reag, cfg)
            except Exception as e:
                app.logger.error('No se pudo marcar como reagendada la cita %s: %s', reagenda_id, e)
        else:
            app.logger.warning('id_status_reagendada no configurado -- no se marca la cita %s', reagenda_id)

    # Reagenda: avisar por email Y WhatsApp (el paciente vino desde WhatsApp).
    # Primera consulta: plantilla de WhatsApp propia (video de bienvenida) y
    # canal 'ambos' -- el email igual va porque lleva el .ics del calendario.
    # Reserva normal: canal automatico (email primero, WhatsApp de respaldo).
    es_primera = (motivo == 'primera_consulta')
    confirm = notify.enviar_confirmacion({
        'nombre': nombre, 'telefono': telefono_nuevo or data.get('telefono', ''),
        'email': email_notif, 'fecha': fecha,
        'fecha_legible': _fecha_legible(fecha), 'hora': hora,
        'doctor_nombre': doctor_nombre, 'motivo_label': motivo_cfg['label'],
        'dur_min': motivo_cfg['duracion_min'],
        'id_agenda': res.get('id_cita'),
        'rut': rut,
    }, cfg, canal=('ambos' if (es_reagenda or es_primera) else None),
       reagenda=es_reagenda, primera=es_primera)

    # Aviso a recepción cuando el motivo lo tiene activado en el panel (ticket
    # "Avisar a recepción"). Independiente de la confirmación al paciente.
    if motivo_cfg.get('notificar_agenda'):
        notify.enviar_aviso_agendamiento({
            'nombre': f"{nombre} {apellido}".strip(),
            'rut_fmt': scheduling.formatear_rut(rut),
            'email': email_notif, 'telefono': telefono_nuevo or telefono,
            'fecha_legible': _fecha_legible(fecha), 'hora': hora,
            'doctor_nombre': doctor_nombre, 'motivo_label': motivo_cfg['label'],
        }, cfg)

    # Paciente NUEVO (su RUT no esta en la base): DentiDesk le creo la ficha
    # como "masculino" -- createAgenda no recibe el sexo y no hay endpoint para
    # corregirla. Se adivina por el nombre (umbral exigente, genero.accion_agenda):
    # si dice hombre no se hace nada; si dice mujer o no se sabe, se avisa a
    # recepcion para corregirla a mano. Solo con DentiDesk real (en mock `rec`
    # siempre es None). Best-effort: la cita ya quedo hecha.
    if rec is None and cfg['dentidesk']['enabled'] and not es_reagenda:
        try:
            decision = pacientes.accion_sexo_agenda(nombre)
            if decision['accion'] != 'nada':
                notify.avisar_recepcion_sexo_paciente_nuevo({
                    'nombre': f"{nombre} {apellido}".strip(),
                    'rut_fmt': scheduling.formatear_rut(rut),
                    'fecha_legible': _fecha_legible(fecha), 'hora': hora,
                    'doctor_nombre': doctor_nombre, 'motivo_label': motivo_cfg['label'],
                }, decision['accion'], decision['sugerencia'])
        except Exception as e:
            app.logger.error('No se pudo avisar el sexo del paciente nuevo %s: %s',
                             _rut_log(rut), e)

    if es_no_soy_yo or es_completar:
        notify.enviar_solicitud_cambio_datos({
            'nombre': f"{rec.get('nombres','')} {rec.get('apellidos','')}".strip() or nombre,
            'rut_fmt': scheduling.formatear_rut(rut),
            'email_antiguo': rec.get('email', ''),
            'email_nuevo': email_nuevo,
            'telefono_antiguo': rec.get('telefono', ''),
            'telefono_nuevo': telefono_nuevo,
            'fecha_legible': _fecha_legible(fecha), 'hora': hora,
            'doctor_nombre': doctor_nombre,
        }, cfg)

    return jsonify({'ok': True, 'id_cita': res.get('id_cita'),
                    'confirmacion': confirm, 'mock': res.get('mock', False),
                    'solicitud_cambio': es_no_soy_yo or es_completar,
                    'reagenda': es_reagenda})

def _anotar_aceptacion(rut, data, id_cita):
    """Deja la evidencia de la casilla de datos personales de la agenda online
    (aceptaciones.py). No rechaza nada: una pagina vieja en cache no la manda."""
    import aceptaciones
    aceptaciones.registrar(rut, 'agenda_online', data.get('consentimiento_version'),
                           ref=id_cita, aceptado=data.get('consentimiento') is True)


def _cita_es_del_rut(cita, rut):
    """True solo si la cita de DentiDesk pertenece a ese RUT. Una cita sin RUT
    registrado NO calza con nadie: ante la duda no se toca una cita ajena."""
    if not cita:
        return False
    de_la_cita = scheduling.limpiar_rut(str(cita.get('PatientDocument') or ''))
    return bool(de_la_cita) and de_la_cita == scheduling.limpiar_rut(str(rut or ''))


def _reagenda_es_del_paciente(cfg, id_agenda, fecha_str, rut):
    """Para el flujo de respaldo (/api/agenda/reservar con reagenda_id_agenda):
    relee la cita vieja y comprueba que sea del mismo RUT. Si no se puede
    comprobar (sin fecha, cita no encontrada, DentiDesk caido) devuelve False y
    la reserva sigue como una hora NUEVA, sin tocar la cita vieja."""
    try:
        f = datetime.strptime((fecha_str or '').strip(), '%Y-%m-%d').date()
        return _cita_es_del_rut(dentidesk.info_cita(cfg, id_agenda, f), rut)
    except Exception:
        return False


@app.route('/api/agenda/reservar-reagenda', methods=['POST'])
@rate_limit('10 per minute')
def agenda_reservar_reagenda():
    """Reagenda preservando el motivo y la duracion ORIGINALES de la cita
    vieja -- el paciente NO elige motivo (a diferencia de /api/agenda/reservar
    con reagenda_id_agenda, que crea la cita nueva con un motivo del menu
    online). Lo usa el link de reagendar cuando /api/agenda/reagendar-info
    pudo precargar doctor+motivo (ver dentidesk.id_reason_por_label)."""
    data = request.json or {}
    cfg = scheduling.load_config()

    if not _verificar_turnstile(data.get('captcha_token', '')):
        return jsonify({'ok': False, 'error': 'Verificación de seguridad fallida. Recarga e intenta de nuevo.'}), 403

    id_agenda = (data.get('id_agenda') or '').strip()
    fecha_original_str = (data.get('fecha_original') or '').strip()
    doctor = data.get('doctor')
    if not id_agenda or not fecha_original_str or doctor not in cfg['doctores']:
        log.warning('reservar-reagenda: parametros invalidos (id_agenda=%s fecha_original=%s doctor=%r)',
                    bool(id_agenda), bool(fecha_original_str), doctor)
        return jsonify({'ok': False, 'error': 'Parametros invalidos', 'codigo': 'sin_parametros'}), 400
    try:
        fecha_original = datetime.strptime(fecha_original_str, '%Y-%m-%d').date()
        fecha = datetime.strptime(data['fecha'], '%Y-%m-%d').date()
    except (KeyError, ValueError):
        log.warning('reservar-reagenda: fecha invalida id_agenda=%s fecha_original=%r fecha=%r',
                    id_agenda, fecha_original_str, data.get('fecha'))
        return jsonify({'ok': False, 'error': 'Fecha invalida', 'codigo': 'fecha_invalida'}), 400
    hora = data.get('hora', '')

    rut = data.get('rut', '')
    if not scheduling.rut_valido(rut):
        log.warning('reservar-reagenda: RUT invalido id_agenda=%s doctor=%s', id_agenda, doctor)
        return jsonify({'ok': False, 'error': 'RUT invalido', 'codigo': 'rut_invalido'}), 400

    # Todo lo que sigue habla con DentiDesk (o depende de datos que trajo esa
    # llamada) -- si revienta (timeout, JSON invalido, etc.) el paciente ya
    # eligio su hora nueva, asi que es peor caso que reagendar-info: debe
    # recibir JSON parseable con un mensaje amable, no la pagina HTML de error
    # 500 de Flask (que el frontend no puede leer).
    try:
        # Releer la cita vieja EN VIVO (no confiar en lo que junto el frontend al
        # abrir el link): motivo, duracion y estado deben ser los actuales.
        c = dentidesk.info_cita(cfg, id_agenda, fecha_original)
        if not c:
            log.warning('reservar-reagenda: cita no encontrada id_agenda=%s fecha=%s', id_agenda, fecha_original)
            return jsonify({'ok': False, 'error': 'No encontramos esa cita. Escríbenos por WhatsApp.', 'codigo': 'cita_no_encontrada'}), 404
        estado_txt = (c.get('Status') or '').lower()
        if any(s in estado_txt for s in _ESTADOS_NO_REAGENDABLES):
            log.warning('reservar-reagenda: cita no vigente id_agenda=%s fecha=%s estado=%r', id_agenda, fecha_original, estado_txt)
            return jsonify({'ok': False, 'error': 'Esta cita ya no está vigente.', 'codigo': 'cita_no_vigente'}), 409
        # El link de reagendar NO es una llave: solo lleva id_agenda + fecha. Sin
        # esta comparacion, cualquiera que conociera el numero de una cita ajena
        # podia marcarla "Re-agendado" y crear otra a su nombre (auditoria 2026-11-10).
        if not _cita_es_del_rut(c, rut):
            log.warning('reservar-reagenda: el RUT enviado no es el de la cita id_agenda=%s', id_agenda)
            return jsonify({'ok': False, 'codigo': 'rut_no_coincide',
                            'error': 'El RUT ingresado no corresponde al paciente de esta cita. '
                                     'Revisa el RUT o escríbenos por WhatsApp.'}), 403
        doctor_real = dentidesk.doc_key_por_nombre(cfg, (c.get('ProfessionalName') or '').strip())
        if doctor_real != doctor:
            log.warning('reservar-reagenda: datos cambiaron id_agenda=%s doctor_esperado=%s doctor_real=%s',
                        id_agenda, doctor, doctor_real)
            return jsonify({'ok': False, 'error': 'Los datos de la cita cambiaron. Intenta de nuevo.', 'codigo': 'datos_cambiaron'}), 409
        motivo_label = (c.get('Reason') or '').strip()
        duracion_min = int(c.get('duration') or 30)
        id_reason = dentidesk.id_reason_por_label(cfg, doctor, motivo_label)
        if not id_reason:
            log.warning('reservar-reagenda: motivo no resuelto id_agenda=%s doctor=%s motivo=%r', id_agenda, doctor, motivo_label)
            return jsonify({'ok': False, 'error': 'No pudimos reagendar automáticamente este motivo. Escríbenos por WhatsApp.', 'codigo': 'motivo_no_resuelto'}), 409

        # Regla de almuerzo (autoritativa, re-derivada de la cita real): una cita de
        # mañana larga de ortodoncia debe mantenerse en la mañana al reagendar.
        hora_original = (c.get('time') or '')[:5]
        solo_manana = scheduling.restriccion_manana_reagenda(cfg, doctor, hora_original, duracion_min)
        corte = cfg['horario'].get('corte_pm', '14:00')
        if solo_manana and hora >= corte:
            log.warning('reservar-reagenda: viola regla de almuerzo id_agenda=%s doctor=%s fecha=%s hora=%s',
                        id_agenda, doctor, fecha, hora)
            return jsonify({'ok': False, 'error': 'Esta cita debe mantenerse en horario de mañana.', 'codigo': 'solo_manana'}), 409

        # Citas que dependen de un aparato o estudio: solo hacia adelante.
        if (scheduling.solo_despues_reagenda(cfg, motivo_label)
                and not scheduling.es_posterior(fecha, hora, fecha_original, hora_original)):
            log.warning('reservar-reagenda: intento de adelantar id_agenda=%s motivo=%r de %s %s a %s %s',
                        id_agenda, motivo_label, fecha_original, hora_original, fecha, hora)
            return jsonify({'ok': False, 'codigo': 'solo_despues',
                            'error': 'Esta cita no se puede adelantar en línea, porque necesitamos ese '
                                     'tiempo para prepararla. Elige una fecha posterior a tu hora actual '
                                     'o escríbenos por WhatsApp.'}), 409

        # Revalidar en backend: ventana + anticipacion + disponibilidad (por
        # duracion, motivo-agnostico -- igual criterio que agenda_disponibilidad_reagendar).
        if not scheduling.dentro_de_ventana(fecha, cfg):
            log.warning('reservar-reagenda: fecha fuera de ventana de agendamiento id_agenda=%s doctor=%s fecha=%s',
                        id_agenda, doctor, fecha)
            return jsonify({'ok': False, 'error': 'No se puede agendar con mas de 60 dias de anticipacion', 'codigo': 'fuera_de_ventana'}), 409
        if not scheduling.cumple_anticipacion(fecha, hora, None, cfg):
            log.warning('reservar-reagenda: no cumple anticipacion minima id_agenda=%s doctor=%s fecha=%s hora=%s',
                        id_agenda, doctor, fecha, hora)
            return jsonify({'ok': False, 'error': 'La hora no cumple la anticipacion minima', 'codigo': 'anticipacion_minima'}), 409
        libres15 = dentidesk.bloques_libres_15(cfg, doctor, fecha)
        libres = dentidesk.horas_que_caben(libres15, duracion_min)
        ocupados = dentidesk.bloques_ocupados(cfg, doctor, fecha)
        if hora not in scheduling.horas_disponibles_libre(doctor, fecha, libres, ocupados, cfg):
            log.warning('reservar-reagenda: hora ya no disponible id_agenda=%s doctor=%s fecha=%s hora=%s',
                        id_agenda, doctor, fecha, hora)
            return jsonify({'ok': False, 'error': 'La hora ya no esta disponible', 'codigo': 'hora_no_disponible'}), 409

        # Email obligatorio para DentiDesk; dedup por RUT (mismo criterio que /reservar)
        import pacientes
        rec = pacientes.lookup(rut) if cfg['dentidesk']['enabled'] else None
        if rec and rec.get('email'):
            email = rec['email']
        else:
            email = (data.get('email') or '').strip()
        if '@' not in email or '.' not in email:
            log.warning('reservar-reagenda: email invalido o faltante id_agenda=%s doctor=%s', id_agenda, doctor)
            return jsonify({'ok': False, 'error': 'El email es obligatorio', 'codigo': 'email_invalido'}), 400

        nombre = _limpiar_nombre(data.get('nombres'))
        apellido = _limpiar_nombre(data.get('apellidos'))
        telefono = (rec.get('telefono') if rec else '') or data.get('telefono', '')
        if rec and rec.get('nombres'):      # mismo criterio que /reservar
            nombre, apellido = rec.get('nombres', ''), rec.get('apellidos', '')

        # Si reagenda para el DIA SIGUIENTE habil, la cita nueva nace "Confirmado
        # por WhatsApp" (32180): el paciente viene interactuando por WhatsApp y
        # eligio una hora inminente -> ya esta confirmada de hecho (pedido del
        # usuario 2026-07-08). Si no, nace "No confirmado" (default de crear_cita).
        id_status_nueva = None
        if scheduling.es_dia_siguiente_habil(fecha):
            id_status_nueva = cfg['dentidesk'].get('id_status_confirmado_whatsapp')

        # enviar_duracion=False por ahora: el campo 'Duration' de createAgenda NO
        # esta confirmado en vivo. Se deja apagado hasta verificar (con una cita de
        # duracion ATIPICA) que DentiDesk lo acepta sin rechazar el createAgenda.
        # Mientras, la cita nueva toma la duracion STANDARD de su IdReason (correcto
        # en la gran mayoria de casos). TODO: activar tras verificar el campo.
        res = dentidesk.crear_cita(
            doc_id=doctor, id_reason=id_reason, duracion_min=duracion_min,
            enviar_duracion=False, id_status=id_status_nueva, target_date=fecha, hora=hora,
            nombre=nombre, apellido=apellido, email=email, telefono=telefono,
            rut=scheduling.limpiar_rut(rut), cfg=cfg,
        )
        if not res.get('ok'):
            log.warning('reservar-reagenda: crear_cita fallo id_agenda=%s doctor=%s fecha=%s', id_agenda, doctor, fecha)
            return jsonify({'ok': False, 'error': 'No se pudo crear la cita', 'codigo': 'error_dentidesk'}), 502
    except Exception:
        log.error('reservar-reagenda: excepcion hablando con DentiDesk id_agenda=%s doctor=%s fecha=%s',
                   id_agenda, doctor, fecha_original, exc_info=True)
        return jsonify({'ok': False, 'error': 'Tuvimos un problema técnico momentáneo con tu reagendamiento. Por favor intenta de nuevo en unos minutos o escríbenos por WhatsApp.', 'codigo': 'error_dentidesk'}), 502

    _refrescar_dia_reservado(doctor, fecha, cfg)
    _anotar_aceptacion(rut, data, res.get('id_cita'))

    try:
        import confirmaciones
        confirmaciones.marcar_enviada(res.get('id_cita'))
    except Exception as e:
        app.logger.error('No se pudo marcar la reagenda %s como confirmada (el '
                         'barrido podria reenviarla): %s', res.get('id_cita'), e)

    # Cita vieja: marcarla "Re-agendado". (updateAgenda solo cambia el estado;
    # no se puede mover ni acortar por la API -- el estado "Re-agendado" NO
    # libera el bloque en DentiDesk, decision del usuario 2026-07-08 de
    # mantener la etiqueta por sobre liberar el horario.) Si falla, se loguea
    # pero NO rompe la reserva nueva (que sí quedó hecha).
    id_status_reag = cfg['dentidesk'].get('id_status_reagendada')
    if id_status_reag:
        try:
            dentidesk.actualizar_estado_cita(id_agenda, id_status_reag, cfg)
            _refrescar_dia_reservado(doctor, fecha_original, cfg)
        except Exception as e:
            app.logger.error('No se pudo marcar como reagendada la cita %s: %s', id_agenda, e)
    else:
        app.logger.warning('id_status_reagendada no configurado -- no se marca la cita %s', id_agenda)

    doctors = read_doctor_data()
    doctor_nombre = doctors.get(doctor, {}).get('name', doctor.title())

    try:
        import stats
        stats.registrar({
            'fecha': fecha.isoformat(), 'hora': hora,
            'paciente_nombre': f"{nombre} {apellido}".strip(),
            'doctor': doctor, 'doctor_nombre': doctor_nombre,
            'motivo': motivo_label, 'motivo_label': motivo_label,
            'especialidad': cfg['doctores'][doctor].get('especialidad', ''),
            'paciente_conocido': bool(rec),
        })
    except Exception:
        pass

    # Reagenda: avisar por email Y WhatsApp (el paciente vino desde WhatsApp).
    confirm = notify.enviar_confirmacion({
        'nombre': nombre, 'telefono': telefono,
        'email': email, 'fecha': fecha,
        'fecha_legible': _fecha_legible(fecha), 'hora': hora,
        'doctor_nombre': doctor_nombre, 'motivo_label': motivo_label,
        'dur_min': duracion_min,
        'rut': rut,
    }, cfg, canal='ambos', reagenda=True)

    return jsonify({'ok': True, 'id_cita': res.get('id_cita'),
                    'confirmacion': confirm, 'mock': res.get('mock', False),
                    'reagenda': True})

@app.route('/api/agenda/reservar-estudio', methods=['POST'])
@rate_limit('10 per minute')
def agenda_reservar_estudio():
    """Estudio Integral de Ortodoncia: agenda las DOS citas (Registros +
    Explicacion del Plan) en una sola operacion. Reglas:
      - SOLO pacientes ya registrados en la base (deben haber tenido una
        consulta previa en la clinica).
      - fecha2 >= fecha1 + separacion_min_dias (config, 14 dias).
      - Ambas horas se revalidan EN VIVO contra DentiDesk antes de crear.
      - Si la 2a cita falla tras crear la 1a, la 1a se cancela (rollback)
        para no dejar el estudio a medias.
    Body: {doctor, fecha1, hora1, fecha2, hora2, rut, captcha_token} o, en vez
    de 'rut', 'link_token': el link del Estudio que va impreso (con QR) en el
    informe de evaluacion. El token resuelve RUT y doctor en el servidor (el
    RUT nunca viaja en la URL) y queda usado al agendar las dos citas."""
    data = request.json or {}
    cfg = scheduling.load_config()

    if not _verificar_turnstile(data.get('captcha_token', '')):
        return jsonify({'ok': False, 'error': 'Verificación de seguridad fallida. Recarga e intenta de nuevo.'}), 403

    comp = cfg['motivos'].get('estudio_integral') or {}
    claves = comp.get('compuesto') or ['estudio_registros', 'estudio_explicacion']
    m1_key, m2_key = claves[0], claves[1]
    sep_min = int(comp.get('separacion_min_dias') or 14)

    doctor = data.get('doctor')
    rut = data.get('rut', '')
    link_token = (data.get('link_token') or '').strip()
    if link_token:
        resuelto_link = link_agenda.resolver(link_token)
        if not resuelto_link.get('ok'):
            motivo_falla = resuelto_link.get('motivo', 'no_existe')
            return jsonify({'ok': False, 'motivo': motivo_falla,
                            'error': _LINK_AGENDA_SIN_SERVIR.get(
                                motivo_falla, _LINK_AGENDA_SIN_SERVIR['no_existe'])}), 409
        if resuelto_link.get('motivo') != 'estudio_integral':
            return jsonify({'ok': False, 'error': 'Este link no es para el Estudio Integral'}), 400
        # Lo que fijo la clinica manda sobre lo que mande el navegador.
        rut = resuelto_link.get('rut', '')
        doctor = resuelto_link.get('doctor') or doctor

    if doctor not in cfg['doctores'] or m1_key not in cfg['motivos'] or m2_key not in cfg['motivos']:
        return jsonify({'ok': False, 'error': 'Parametros invalidos'}), 400

    if not scheduling.rut_valido(rut):
        return jsonify({'ok': False, 'error': 'RUT invalido'}), 400
    try:
        fecha1 = datetime.strptime(data.get('fecha1', ''), '%Y-%m-%d').date()
        fecha2 = datetime.strptime(data.get('fecha2', ''), '%Y-%m-%d').date()
    except (ValueError, TypeError):
        return jsonify({'ok': False, 'error': 'Fecha invalida'}), 400
    hora1 = data.get('hora1', ''); hora2 = data.get('hora2', '')

    if (fecha2 - fecha1).days < sep_min:
        return jsonify({'ok': False, 'error': f'La Explicación del Plan debe ser al menos {sep_min} días después de los Registros'}), 409

    # Gate: solo pacientes con ficha en la base local (consulta previa).
    import pacientes
    rec = pacientes.lookup(rut) if cfg['dentidesk']['enabled'] else \
        {'nombres': data.get('nombres', 'Demo'), 'apellidos': data.get('apellidos', ''),
         'email': data.get('email', 'demo@demo.cl'), 'telefono': data.get('telefono', '')}
    if not rec:
        return jsonify({'ok': False, 'error': 'El Estudio Integral está disponible solo para pacientes que ya han tenido una consulta en la clínica. Si aún no ha venido, agende primero una Primera Consulta.'}), 403

    # Contacto SIEMPRE desde la ficha registrada (dedup garantizado en DentiDesk).
    email = (rec.get('email') or '').strip()
    telefono = (rec.get('telefono') or '').strip() or (data.get('telefono') or '').strip()
    nombre = (rec.get('nombres') or '').strip()
    apellido = (rec.get('apellidos') or '').strip()
    if '@' not in email:
        return jsonify({'ok': False, 'error': 'Su ficha no tiene email registrado. Escríbanos por WhatsApp y lo agendamos.'}), 409

    # Revalidar ambas horas: reglas locales + disponibilidad FRESCA de DentiDesk.
    for f, h, mk in ((fecha1, hora1, m1_key), (fecha2, hora2, m2_key)):
        if not scheduling.dentro_de_ventana(f, cfg):
            return jsonify({'ok': False, 'error': 'No se puede agendar con mas de 60 dias de anticipacion'}), 409
        if not scheduling.cumple_anticipacion(f, h, cfg['motivos'][mk], cfg):
            return jsonify({'ok': False, 'error': 'La hora no cumple la anticipacion minima'}), 409
        libres_d, ocupados_d = dentidesk.disponibilidad_real(doctor, f, mk, cfg)
        if h not in scheduling.horas_disponibles(doctor, f, mk, libres_d, ocupados_d, cfg):
            return jsonify({'ok': False, 'error': f'La hora de las {h} del {_fecha_legible(f)} ya no está disponible'}), 409

    rut_limpio = scheduling.limpiar_rut(rut)
    res1 = dentidesk.crear_cita(doc_id=doctor, motivo_key=m1_key, target_date=fecha1, hora=hora1,
                                nombre=nombre, apellido=apellido, email=email, telefono=telefono,
                                rut=rut_limpio, cfg=cfg)
    if not res1.get('ok'):
        return jsonify({'ok': False, 'error': 'No se pudo crear la cita de Registros'}), 502

    try:
        res2 = dentidesk.crear_cita(doc_id=doctor, motivo_key=m2_key, target_date=fecha2, hora=hora2,
                                    nombre=nombre, apellido=apellido, email=email, telefono=telefono,
                                    rut=rut_limpio, cfg=cfg)
    except Exception as e:
        app.logger.error('crear_cita explicacion fallo: %s', e)
        res2 = {'ok': False}
    if not res2.get('ok'):
        # Rollback: cancelar la cita de registros para no dejar el estudio cojo.
        id_cancel = cfg['dentidesk'].get('id_status_cancelado')
        if res1.get('id_cita') and id_cancel:
            try:
                dentidesk.actualizar_estado_cita(res1['id_cita'], id_cancel, cfg)
            except Exception as e:
                app.logger.error('Rollback de registros %s fallo: %s', res1.get('id_cita'), e)
        return jsonify({'ok': False, 'error': 'No se pudo agendar la segunda cita, y la primera fue anulada. Intente nuevamente o escríbanos por WhatsApp.'}), 502

    _refrescar_dia_reservado(doctor, fecha1, cfg)
    _refrescar_dia_reservado(doctor, fecha2, cfg)

    if link_token:
        try:
            link_agenda.marcar_usado(link_token)
        except Exception as e:
            app.logger.error('No se pudo marcar usado el link del estudio: %s', e)

    # Que el barrido de confirmaciones no las reenvie.
    try:
        import confirmaciones
        confirmaciones.marcar_enviada(res1.get('id_cita'))
        confirmaciones.marcar_enviada(res2.get('id_cita'))
    except Exception as e:
        app.logger.error('No se pudieron marcar las citas del estudio (%s, %s) como '
                         'confirmadas; el barrido podria reenviarlas: %s',
                         res1.get('id_cita'), res2.get('id_cita'), e)

    # DECISION (tarea B1): 'estudio_integral' NO esta en
    # paciente_estado._MOTIVO_KEY_A_ESTADO (solo mapea control_fijo/
    # alineadores/removible/pasivo/control_evolucion). Semanticamente, quien
    # llega a agendar el Estudio Integral YA tuvo su Primera Consulta (es el
    # gate 'solo_pacientes_existentes' de mas arriba) y sigue en la MISMA
    # etapa clinica que 'control_evolucion' clasifica como 'primera_consulta'
    # -- por eso se registra con esa key en vez de 'estudio_integral' (que el
    # modulo no reconoceria y dejaria el registro sin tocar). Best-effort:
    # ambas citas ya quedaron creadas arriba, un fallo aca no las revierte.
    try:
        paciente_estado.registrar_reserva_online(rut, 'control_evolucion')
    except Exception as e:
        app.logger.error('No se pudo registrar estado del paciente %s (estudio integral): %s', _rut_log(rut), e)

    doctors = read_doctor_data()
    doctor_nombre = doctors.get(doctor, {}).get('name', doctor.title())

    # Estadisticas: una fila por cita (con su motivo real).
    try:
        import stats
        for f, h, mk in ((fecha1, hora1, m1_key), (fecha2, hora2, m2_key)):
            stats.registrar({
                'fecha': f.isoformat(), 'hora': h,
                'paciente_nombre': f"{nombre} {apellido}".strip(),
                'doctor': doctor, 'doctor_nombre': doctor_nombre,
                'motivo': mk, 'motivo_label': cfg['motivos'][mk]['label'],
                'especialidad': cfg['especialidades'].get(cfg['motivos'][mk].get('especialidad', ''), {}).get('label', ''),
                'paciente_conocido': True,
            })
    except Exception:
        pass

    # Confirmacion al paciente: una por cita (cada una con su .ics), mismo
    # pipeline que una reserva normal (email primero, WhatsApp de respaldo).
    confirmaciones_env = []
    for f, h, mk in ((fecha1, hora1, m1_key), (fecha2, hora2, m2_key)):
        mcfg = cfg['motivos'][mk]
        confirmaciones_env.append(notify.enviar_confirmacion({
            'nombre': nombre, 'telefono': telefono, 'email': email,
            'fecha': f, 'fecha_legible': _fecha_legible(f), 'hora': h,
            'doctor_nombre': doctor_nombre, 'motivo_label': mcfg['label'],
            'dur_min': mcfg['duracion_min'],
            'rut': rut,
        }, cfg))

    # Aviso a recepcion (un solo correo con ambas citas).
    try:
        notify.enviar_aviso_agendamiento({
            'nombre': f"{nombre} {apellido}".strip(),
            'rut_fmt': scheduling.formatear_rut(rut),
            'email': email, 'telefono': telefono,
            'fecha_legible': f'{_fecha_legible(fecha1)} {hora1} (Registros) y {_fecha_legible(fecha2)} {hora2} (Explicación del Plan)',
            'hora': '',
            'doctor_nombre': doctor_nombre,
            'motivo_label': 'Estudio Integral de Ortodoncia (2 citas)',
        }, cfg)
    except Exception:
        pass

    return jsonify({'ok': True,
                    'id_cita1': res1.get('id_cita'), 'id_cita2': res2.get('id_cita'),
                    'confirmaciones': confirmaciones_env,
                    'mock': res1.get('mock', False)})

@app.route('/api/agenda/confirmaciones/run', methods=['POST'])
def confirmaciones_run():
    """Dispara el barrido de confirmaciones manualmente (protegido por ADMIN_TOKEN).
    La 1a corrida SIEMBRA (registra lo existente sin enviar). Util para sembrar al
    activar el sistema y para probar. ?dias=90 ajusta la ventana."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import confirmaciones
    try:
        dias = max(1, min(180, int(request.args.get('dias', 90))))
    except (TypeError, ValueError):
        dias = 90
    return jsonify(confirmaciones.barrer_y_confirmar(dias_adelante=dias))

@app.route('/api/whatsapp/test', methods=['POST'])
def whatsapp_test():
    """Envia UNA plantilla de WhatsApp de prueba (protegido por ADMIN_TOKEN).
    Sirve para verificar la Cloud API sin agendar una cita real.
    Body JSON: { telefono, plantilla?, nombre?, doctor?, fecha?, hora? }
      plantilla: 'confirmacion_hora' (default) | 'recordatorio_semana' |
                 'recordatorio_dia' | 'inasistencia_reagendar' |
                 'conversacion_general' | 'consentimiento_informado' |
                 'reagenda_confirmada' | 'recordatorio_control_dr_vial' |
                 'primera_consulta'
    El destinatario debe estar registrado como número de prueba en Meta."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.json or {}
    tel = (data.get('telefono') or '').strip()
    if not tel:
        return jsonify({'ok': False, 'error': 'Falta telefono'}), 400

    nombre = data.get('nombre', 'Juan')
    doctor = data.get('doctor', 'Octavio Del Real')
    fecha  = data.get('fecha', 'martes 8 de julio')
    hora   = data.get('hora', '10:30')
    plantilla = data.get('plantilla', 'confirmacion_hora')
    # id_agenda: para pruebas sueltas (no ligadas a una cita real) alcanza un
    # valor cualquiera -- solo viaja en el payload del boton, no se usa hasta
    # que alguien lo toque de verdad.
    id_agenda = str(data.get('id_agenda', '000000'))
    # fecha_iso (YYYY-MM-DD): la fecha REAL de la cita, para que el boton
    # Reagendar arme el link con &fecha= y active la precarga de doctor+motivo.
    # Sin esto (pruebas sueltas), el link abre el wizard completo.
    fecha_iso = str(data.get('fecha_iso', ''))

    envio = {
        'confirmacion_hora':      lambda: wa_cloud.enviar_confirmacion_hora(tel, nombre, doctor, fecha, hora),
        'recordatorio_semana':    lambda: wa_cloud.enviar_recordatorio_semana(tel, nombre, doctor, fecha, hora, id_agenda, fecha_iso=fecha_iso),
        'recordatorio_dia':       lambda: wa_cloud.enviar_recordatorio_dia(tel, nombre, doctor, fecha, hora, id_agenda, fecha_iso=fecha_iso),
        'inasistencia_reagendar': lambda: wa_cloud.enviar_inasistencia_reagendar(tel, nombre, fecha, id_agenda, fecha_iso=fecha_iso),
        'conversacion_general':   lambda: wa_cloud.enviar_conversacion_general(tel, nombre, data.get('motivo', 'una consulta general')),
        'consentimiento_informado': lambda: wa_cloud.enviar_consentimiento(
            tel, nombre, data.get('tipo_label', 'Consentimiento de Ortodoncia'),
            data.get('link', 'https://ortodonciarichard.cl/consentimiento?token=PRUEBA')),
        'reagenda_confirmada':    lambda: wa_cloud.enviar_reagenda_confirmada(tel, nombre, doctor, fecha, hora),
        # Recordatorio de control (recaptacion): 'fecha' aca es la del ULTIMO
        # control, no la de una cita futura. El boton que responde es el
        # tercero ("Agendar por WhatsApp"); tocarlo dispara el webhook igual
        # que en un envio real, asi que sirve para probar el circuito completo.
        'recordatorio_control_dr_vial': lambda: wa_cloud.enviar_recordatorio_control(
            tel, nombre, doctor, fecha, id_agenda, fecha_iso=fecha_iso),
        'primera_consulta':       lambda: wa_cloud.enviar_primera_consulta(
            tel, nombre, doctor, fecha, hora, video_url=data.get('video_url'),
            id_agenda=id_agenda, fecha_iso=fecha_iso),
    }.get(plantilla)
    if not envio:
        return jsonify({'ok': False, 'error': f'Plantilla no valida: {plantilla}'}), 400

    try:
        res = envio()
        return jsonify({'ok': True, 'plantilla': plantilla, 'resultado': res})
    except wa_cloud.WhatsAppCloudError as e:
        return jsonify({'ok': False, 'error': str(e)}), 502

@app.route('/api/whatsapp/test-texto-libre', methods=['POST'])
def whatsapp_test_texto_libre():
    """Envia un mensaje de TEXTO LIBRE (no plantilla) de diagnostico (protegido
    por ADMIN_TOKEN). Solo funciona si el destinatario escribio a la clinica
    en las ultimas 24h (ventana de servicio al cliente) -- sirve para descartar
    problemas especificos de plantillas vs. problemas de conectividad/numero."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.json or {}
    tel = (data.get('telefono') or '').strip()
    texto = (data.get('texto') or 'Mensaje de prueba (texto libre) - Ortodoncia Richard').strip()
    if not tel:
        return jsonify({'ok': False, 'error': 'Falta telefono'}), 400
    try:
        res = wa_cloud.enviar_texto_libre(tel, texto)
        return jsonify({'ok': True, 'resultado': res})
    except wa_cloud.WhatsAppCloudError as e:
        return jsonify({'ok': False, 'error': str(e)}), 502

@app.route('/api/whatsapp/subscribed-apps', methods=['GET', 'POST'])
def whatsapp_subscribed_apps():
    """Diagnostico (protegido por ADMIN_TOKEN): consulta (GET) o suscribe (POST)
    la app actual a los webhooks de una WABA especifica via /subscribed_apps.
    Configurar la URL/token del webhook a nivel de app NO alcanza -- cada WABA
    debe tener la app suscrita explicitamente ahi para que reenvie sus eventos."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.json if request.method == 'POST' else request.args
    waba_id = (data.get('waba_id') or '').strip()
    if not waba_id:
        return jsonify({'ok': False, 'error': 'Falta waba_id'}), 400
    cfg = wa_cloud._config()
    if not cfg['token']:
        return jsonify({'ok': False, 'error': 'Falta WA_TOKEN'}), 400
    url = f"https://graph.facebook.com/{cfg['api_version']}/{waba_id}/subscribed_apps"
    headers = {'Authorization': f"Bearer {cfg['token']}"}
    try:
        if request.method == 'GET':
            resp = wa_cloud.requests.get(url, headers=headers, timeout=10)
        else:
            resp = wa_cloud.requests.post(url, headers=headers, timeout=10)
        return jsonify({'ok': resp.status_code < 400, 'status_code': resp.status_code, 'body': resp.json()})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 502

@app.route('/api/whatsapp/plantillas', methods=['GET'])
def whatsapp_plantillas():
    """Diagnostico (protegido por ADMIN_TOKEN): lista las plantillas de la WABA
    con su estado, categoria y el LARGO del cuerpo en caracteres.

    Motivo del largo: WhatsApp colapsa el cuerpo con un "Leer mas" cuando se
    pasa de cierto tamanio (Meta no publica el umbral). Comparar contra las
    plantillas que ya funcionan sin truncarse da el limite empirico -- es la
    unica forma honesta de saber cuanto hay que recortar. El cuerpo vive solo
    en Meta, no en este repo, por eso hay que preguntarselo a la Graph API.

    Query: waba_id (default: WA_WABA_ID, y si tampoco esta, la WABA real)."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    # El ID de la WABA real queda como ultimo recurso. NO es un secreto (sin WA_TOKEN
    # no sirve de nada), pero se puede sobrescribir con la env var WA_WABA_ID para no
    # tenerlo fijo en un repo publico. Ver DATOS-PRIVADOS.md.
    waba_id = (request.args.get('waba_id') or os.environ.get('WA_WABA_ID')
               or '106738482086473').strip()
    cfg = wa_cloud._config()
    if not cfg['token']:
        return jsonify({'ok': False, 'error': 'Falta WA_TOKEN'}), 400

    url = f"https://graph.facebook.com/{cfg['api_version']}/{waba_id}/message_templates"
    params = {'fields': 'name,status,category,language,components', 'limit': 100}
    headers = {'Authorization': f"Bearer {cfg['token']}"}
    try:
        resp = wa_cloud.requests.get(url, params=params, headers=headers, timeout=15)
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 502
    if resp.status_code >= 400:
        return jsonify({'ok': False, 'error': f'Meta respondio {resp.status_code}: {resp.text[:300]}'}), 502

    out = []
    for t in (resp.json() or {}).get('data', []):
        cuerpo = ''
        n_botones = 0
        for c in t.get('components', []) or []:
            if c.get('type') == 'BODY':
                cuerpo = c.get('text') or ''
            elif c.get('type') == 'BUTTONS':
                n_botones = len(c.get('buttons') or [])
        out.append({
            'nombre': t.get('name'),
            'estado': t.get('status'),
            'categoria': t.get('category'),
            'idioma': t.get('language'),
            # Largo del cuerpo CRUDO (con los {{n}} sin reemplazar): al enviarlo
            # los valores reales suelen ser mas largos que el placeholder, asi
            # que este numero es un piso, no el largo final.
            'largo_cuerpo': len(cuerpo),
            'botones': n_botones,
            'cuerpo': cuerpo,
        })
    out.sort(key=lambda x: x['largo_cuerpo'], reverse=True)
    return jsonify({'ok': True, 'waba_id': waba_id, 'plantillas': out})


# ⚠️ Endpoint PUBLICO que, dado un RUT, dice si esa persona tiene horas en la
# clinica, con que doctor y por que motivo. Lo necesita el aviso de doble
# agendamiento del modal. El limite bajo acota el barrido de RUTs; la proteccion
# de fondo (exigir que el paciente pruebe su identidad) no es posible en este
# flujo, donde el RUT es justamente lo primero que se pide.
_CITAS_FUT_CACHE = {}        # RUT limpio -> (monotonic, citas)
_CITAS_FUT_TTL = 60
_CITAS_FUT_LOCK = _threading.Lock()


@app.route('/api/agenda/citas-futuras', methods=['GET'])
@rate_limit('10 per minute')
def agenda_citas_futuras():
    """Citas activas futuras del paciente (por RUT), para avisar de doble
    agendamiento. Escaneo en segundo plano desde el frontend (tarda unos segundos).

    Acepta 'link_token' como alternativa a 'rut' -- en modo link (F2) el
    frontend nunca conoce el RUT del paciente, asi que lo resuelve del token
    igual que /api/agenda/reservar. Si no viene ninguno, o el token no
    resuelve, sigue el comportamiento de siempre (RUT invalido -> 400)."""
    rut = request.args.get('rut', '')
    if not scheduling.rut_valido(rut):
        link_token = (request.args.get('link_token') or '').strip()
        if link_token:
            resuelto_link = link_agenda.resolver(link_token)
            if resuelto_link.get('ok'):
                rut = resuelto_link['rut']
    if not scheduling.rut_valido(rut):
        return jsonify({'ok': False, 'error': 'RUT invalido'}), 400
    if _tope_ruts_excedido(rut):
        return _respuesta_tope_ruts()
    # Cache corto por RUT: absorbe reintentos y dobles clics sin volver a barrer la agenda.
    clave = scheduling.limpiar_rut(rut)
    ahora = _time.monotonic()
    # Ruta PUBLICA: el numero de la cita (id_agenda) nunca sale de aca -- era lo
    # que permitia armar a mano un link de reagendar de otra persona. En reagenda
    # el frontend manda ?excluir=<id> y la cita propia se filtra en el servidor.
    excluir = ''.join(ch for ch in request.args.get('excluir', '') if ch.isdigit())

    def _publicas(lista):
        return [{k: v for k, v in c.items() if k != 'id_agenda'} for c in lista
                if not (excluir and str(c.get('id_agenda') or '') == excluir)]

    with _CITAS_FUT_LOCK:
        hit = _CITAS_FUT_CACHE.get(clave)
        if hit and ahora - hit[0] < _CITAS_FUT_TTL:
            return jsonify({'ok': True, 'citas': _publicas(hit[1])})
    cfg = scheduling.load_config()
    try:
        citas = dentidesk.citas_futuras_paciente(rut, cfg)
    except Exception:
        return jsonify({'ok': True, 'citas': []})      # con falla NO se cachea
    with _CITAS_FUT_LOCK:
        if len(_CITAS_FUT_CACHE) > 500:
            for k in [k for k, v in _CITAS_FUT_CACHE.items() if ahora - v[0] >= _CITAS_FUT_TTL]:
                _CITAS_FUT_CACHE.pop(k, None)
        _CITAS_FUT_CACHE[clave] = (ahora, citas)
    return jsonify({'ok': True, 'citas': _publicas(citas)})


# ── Links de agenda pre-cargados (F2 -> paciente) ────────────────────────────
# La secretaria, con la ficha abierta en DentiDesk, genera un link corto que ya
# trae RUT + doctor + motivo elegidos; el paciente solo elige fecha/hora. Ver
# admin/link_agenda.py para el modulo que guarda/resuelve el token.

# Mensaje unico para las 3 formas en que un link deja de servir -- todas
# derivan a WhatsApp, que es el canal de respaldo humano de todo el proyecto.
_LINK_AGENDA_SIN_SERVIR = {
    'no_existe': 'Este link no es válido. Escríbenos por WhatsApp y te ayudamos a agendar.',
    'expirado':  'Este link ya venció. Escríbenos por WhatsApp y te ayudamos a agendar.',
    'usado':     'Este link ya se usó. Escríbenos por WhatsApp y te ayudamos a agendar.',
}

_TITULOS_DOCTOR = ('dr.', 'dr', 'dra.', 'dra', 'sr.', 'sr', 'sra.', 'sra', 'srta.', 'srta')


def _doc_key_flexible(cfg, texto):
    """Dado el texto de doctor que trae el modal de F2 ("Dr. Alberto Del Real
    V."), devuelve la LISTA de keys de cfg['doctores'] que matchean -- una
    lista (no un solo key) para que el llamador distinga 0/1/>1 matches
    (CONTINGENCIA 4: doctor ambiguo o no encontrado => la secretaria elige a
    mano en un <select>).

    Primero intenta el match EXACTO que ya usa dentidesk.doc_key_por_nombre
    (compara tal cual contra 'professional_name'). Si no hay match, normaliza
    el texto (dentidesk._norm_motivo: minusculas, sin tildes, espacios
    colapsados -- mismo normalizador que usa el resto del proyecto para este
    tipo de comparacion difusa), le quita titulos (Dr./Dra./Sr./Sra./Srta.) e
    iniciales sueltas al final (tokens de 1 letra, con o sin punto -- la "V."
    de "Alberto Del Real V.") y compara por INCLUSION contra el nombre
    normalizado de cada doctor."""
    texto = (texto or '').strip()
    if not texto:
        return []

    exacto = dentidesk.doc_key_por_nombre(cfg, texto)
    if exacto:
        return [exacto]

    tokens = dentidesk._norm_motivo(texto).split()
    tokens = [t for t in tokens if t not in _TITULOS_DOCTOR]
    while tokens and len(tokens[-1].rstrip('.')) <= 1:
        tokens.pop()
    candidato = ' '.join(tokens)
    if not candidato:
        return []

    encontrados = []
    for k, dc in cfg['doctores'].items():
        if k.startswith('_') or not isinstance(dc, dict):
            continue
        nombre_norm = dentidesk._norm_motivo(dc.get('professional_name', ''))
        if nombre_norm and (candidato in nombre_norm or nombre_norm in candidato):
            encontrados.append(k)
    return encontrados


def _doctores_para_select(cfg, especialidad=None):
    """Lista {key,nombre} de doctores que atienden online, para que el F2
    arme un <select> cuando _doc_key_flexible no pudo resolver solo. Si se
    pide una especialidad, prioriza los que la comparten (es lo util para la
    secretaria: el motivo ya fija la especialidad); si ninguno la comparte
    (config rara / especialidad vacia), cae a TODOS los que atienden en vez de
    devolver una lista vacia que no ayuda en nada."""
    doctors_data = read_doctor_data()

    def _armar(keys):
        out = []
        for k in keys:
            dc = cfg['doctores'].get(k, {})
            info = doctors_data.get(k, {})
            out.append({'key': k, 'nombre': info.get('name', dc.get('professional_name', k.title()))})
        return out

    atienden = [k for k, dc in cfg['doctores'].items()
                if not k.startswith('_') and isinstance(dc, dict) and dc.get('atiende')]
    if especialidad:
        de_la_especialidad = [k for k in atienden if cfg['doctores'][k].get('especialidad') == especialidad]
        if de_la_especialidad:
            return _armar(de_la_especialidad)
    return _armar(atienden)


@app.route('/api/asistente/link-agenda', methods=['POST'])
def asistente_link_agenda():
    """Genera un link de agenda pre-cargado (RUT + doctor + motivo) para que
    el F2 se lo mande al paciente. Body: {rut, doctor_texto, motivo, id_agenda?,
    doctor_key?}. Protegido por ADMIN_TOKEN (lo llama la extension F2, no un
    paciente)."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403

    data = request.json or {}
    cfg = scheduling.load_config()

    rut = data.get('rut', '')
    if not scheduling.rut_valido(rut):
        return jsonify({'ok': False, 'error': 'RUT invalido'}), 400

    motivo = data.get('motivo')
    if motivo not in cfg['motivos']:
        return jsonify({'ok': False, 'error': 'Motivo invalido'}), 400
    motivo_cfg = cfg['motivos'][motivo]
    # Estudio Integral (compuesto, 2 citas) SI va por link: la pagina lo manda
    # al flujo de dos etapas y /reservar-estudio acepta el link_token. Los
    # sub-motivos ocultos (registros/explicacion sueltos) no: el link agendaria
    # media cita del Estudio.
    if motivo_cfg.get('oculto'):
        return jsonify({'ok': False, 'error': 'Ese motivo es parte del Estudio Integral: '
                                              'genera el link del Estudio completo'}), 400

    # doctor_key (explicito, elegido a mano por la secretaria en un <select>
    # de una ambiguedad previa) tiene PRECEDENCIA sobre doctor_texto -- si
    # viene y es un doctor real que atiende, se usa directo sin matchear texto.
    doctor_key = (data.get('doctor_key') or '').strip()
    if doctor_key:
        dc_explicito = cfg['doctores'].get(doctor_key)
        if not (isinstance(dc_explicito, dict) and dc_explicito.get('atiende')):
            return jsonify({'ok': False, 'error': 'doctor_key invalido'}), 400
        doc_matches = [doctor_key]
    else:
        doc_matches = _doc_key_flexible(cfg, data.get('doctor_texto') or '')

    if len(doc_matches) != 1:
        return jsonify({
            'ok': False,
            'error': 'No se encontró un único doctor: elige de la lista.' if not doc_matches
                     else 'Ese texto matchea más de un doctor: elige de la lista.',
            'doctores': _doctores_para_select(cfg, motivo_cfg.get('especialidad')),
        }), 422

    doc_id = doc_matches[0]
    doc_cfg = cfg['doctores'][doc_id]
    if doc_cfg.get('especialidad') != motivo_cfg.get('especialidad'):
        return jsonify({'ok': False,
                        'error': 'El doctor elegido no atiende la especialidad de ese motivo'}), 400

    # El paciente que llega por link NO escribe su email (el wizard se lo salta
    # entero), asi que el de su ficha es el unico que hay -- y DentiDesk exige
    # email para crear la cita. Si falta, se corta ACA: la secretaria tiene la
    # ficha abierta y puede agregarlo, mientras que el paciente al final del
    # flujo solo veria un error sin salida.
    import pacientes
    rec = pacientes.lookup(rut)
    if not rec or not (rec.get('email') or '').strip():
        return jsonify({'ok': False, 'error': 'Este paciente no tiene email registrado en su ficha. '
                                              'Agrégalo en DentiDesk, guarda, y vuelve a generar el link.'}), 409
    nombre = f"{rec.get('nombres', '')} {rec.get('apellidos', '')}".strip()

    link = link_agenda.crear(rut, doc_id, motivo, cfg, id_agenda_origen=data.get('id_agenda', ''))
    return jsonify({'ok': True, 'url': link['url'], 'expira': link['expira'], 'nombre': nombre})


# 10/min: mismo criterio que /api/agenda/paciente -- es un oraculo (dado un
# token, dice si hay un paciente detras), asi que va con el mismo limite bajo.
@app.route('/api/agenda/link-info', methods=['GET'])
@rate_limit('10 per minute')
def agenda_link_info():
    """Resuelve un token de link pre-cargado para que la pagina de agenda
    salte directo a elegir hora. PUBLICA (el paciente la abre sin sesion) --
    por eso SOLO devuelve datos ENMASCARADOS: nunca el RUT completo ni el
    email completo (pacientes.display() ya viene enmascarado, igual que usa
    dentidesk.buscar_paciente)."""
    token = (request.args.get('token') or '').strip()
    resuelto = link_agenda.resolver(token)
    if not resuelto.get('ok'):
        motivo_falla = resuelto.get('motivo', 'no_existe')
        # no_existe: el token nunca existio (404, "no encontrado").
        # expirado/usado: existio pero ya no sirve (410 Gone -- el recurso
        # existio y dejo de estar disponible, mas preciso que un 404 generico).
        status = 404 if motivo_falla == 'no_existe' else 410
        return jsonify({'ok': False, 'motivo': motivo_falla,
                        'error': _LINK_AGENDA_SIN_SERVIR.get(
                            motivo_falla, _LINK_AGENDA_SIN_SERVIR['no_existe'])}), status

    cfg = scheduling.load_config()
    doctors_data = read_doctor_data()
    doc_id = resuelto.get('doctor', '')
    doc_info = doctors_data.get(doc_id, {})
    motivo_id = resuelto.get('motivo', '')
    motivo_cfg = cfg['motivos'].get(motivo_id, {}) if isinstance(cfg['motivos'].get(motivo_id), dict) else {}

    import pacientes
    rec = pacientes.lookup(resuelto.get('rut', ''))
    paciente_masked = pacientes.display(rec) if rec else {}

    return jsonify({
        'ok': True,
        'doctor': {'key': doc_id, 'nombre': doc_info.get('name', doc_id.title() if doc_id else ''),
                  'foto': doc_info.get('photo', '')},
        'motivo': {'key': motivo_id, 'label': motivo_cfg.get('label', '')},
        'paciente': {
            'nombres': paciente_masked.get('nombres', ''),
            'email_masked': paciente_masked.get('email_masked', ''),
            'telefono_masked': paciente_masked.get('telefono_masked', ''),
        },
    })


@app.route('/api/agenda/evento', methods=['POST'])
@rate_limit('120 per minute')
def agenda_evento():
    """Telemetria anonima del flujo de agendamiento (para el embudo). Sin datos
    personales: solo un id de sesion anonimo, el paso, y latencia opcional."""
    data = request.json or {}
    import stats as _stats
    ok = _stats.registrar_evento(data.get('sesion', ''), data.get('paso', ''),
                                 data.get('ms'))
    return jsonify({'ok': bool(ok)})

@app.route('/api/agenda/stats', methods=['GET'])
def agenda_stats():
    """Estadisticas de agendamiento (para el panel). Protegido por ADMIN_TOKEN.
    Funciona en produccion (Render) porque la data vive en el disco persistente.
    Filtros opcionales: ?desde=YYYY-MM-DD&hasta=YYYY-MM-DD (por fecha de la cita)."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import stats as _stats
    def _parse(s):
        try:
            return datetime.strptime(s, '%Y-%m-%d').date()
        except (TypeError, ValueError):
            return None
    desde = _parse(request.args.get('desde'))
    hasta = _parse(request.args.get('hasta'))
    return jsonify({'ok': True,
                    **_stats.resumen(desde=desde, hasta=hasta),
                    'funnel': _stats.resumen_funnel(desde=desde, hasta=hasta)})

@app.route('/api/agenda/stats/citas', methods=['GET'])
def agenda_stats_citas():
    """Ultimas N reservas registradas (protegido por ADMIN_TOKEN), para revisar
    o eliminar del registro una reserva de prueba que altera las estadisticas.
    ?n=20 (default 20)."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import stats as _stats
    try:
        n = min(max(int(request.args.get('n', 20)), 1), 200)
    except ValueError:
        n = 20
    return jsonify({'ok': True, 'citas': _stats.ultimos(n)})

@app.route('/api/agenda/stats/citas', methods=['DELETE'])
def agenda_stats_citas_eliminar():
    """Elimina una reserva del registro de estadisticas por su 'ts' (protegido
    por ADMIN_TOKEN). No toca DentiDesk ni la agenda real -- solo el archivo de
    estadisticas locales."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import stats as _stats
    data = request.json or {}
    ts = (data.get('ts') or '').strip()
    if not ts:
        return jsonify({'ok': False, 'error': 'Falta ts'}), 400
    eliminados = _stats.eliminar(ts)
    return jsonify({'ok': True, 'eliminados': eliminados})

@app.route('/api/scheduling-config', methods=['GET'])
def get_scheduling_config():
    """Para el panel admin: devuelve doctores, motivos, especialidades y reglas."""
    cfg = scheduling.load_config()
    doctores = {k: v for k, v in cfg['doctores'].items()
                if not k.startswith('_') and isinstance(v, dict)}
    motivos = [
        {'key': k, 'label': v.get('label',''), 'especialidad': v.get('especialidad',''),
         'duracion_min': v.get('duracion_min', 15), 'urgencia': bool(v.get('urgencia')),
         'notificar_agenda': bool(v.get('notificar_agenda')),
         'id_reason': v.get('id_reason', '')}
        for k, v in cfg['motivos'].items()
        if not k.startswith('_') and isinstance(v, dict)
    ]
    especialidades = [
        {'key': k, 'label': v.get('label', '')}
        for k, v in cfg['especialidades'].items()
        if not k.startswith('_') and isinstance(v, dict)
    ]
    return jsonify({
        'doctores': doctores,
        'motivos': motivos,
        'especialidades': especialidades,
        'reglas': cfg['reglas'],
        'motivos_solo_despues': cfg.get('motivos_solo_despues') or [],
        'motivos_dentidesk': sorted(k for k in (cfg.get('motivos_id_reason_extra') or {})
                                    if not k.startswith('_')),
        'sabias_que': [s for s in (cfg.get('sabias_que') or []) if isinstance(s, str)],
        'dentidesk_enabled': cfg['dentidesk']['enabled'],
    })

@app.route('/api/scheduling-config', methods=['POST'])
def set_scheduling_config():
    """Guarda cambios de doctores, motivos, especialidades y reglas (sin tocar codigo)."""
    data = request.json or {}
    cfg = scheduling.load_config()

    if 'anticipacion_minima_horas' in data:
        cfg['reglas']['anticipacion_minima_horas'] = max(0, int(data['anticipacion_minima_horas']))

    if 'sabias_que' in data:
        cfg['sabias_que'] = [str(s).strip() for s in (data['sabias_que'] or [])
                             if str(s).strip()][:30]

    if 'motivos_solo_despues' in data:
        conocidos = cfg.get('motivos_id_reason_extra') or {}
        cfg['motivos_solo_despues'] = sorted({m for m in (data['motivos_solo_despues'] or [])
                                              if isinstance(m, str) and m in conocidos
                                              and not m.startswith('_')})

    for doc_id, doc_changes in (data.get('doctores') or {}).items():
        if doc_id not in cfg['doctores']:
            continue
        if 'atiende' in doc_changes:
            cfg['doctores'][doc_id]['atiende'] = bool(doc_changes['atiende'])
        for franja, valor in (doc_changes.get('ocupacion') or {}).items():
            if franja in cfg['doctores'][doc_id]['ocupacion']:
                cfg['doctores'][doc_id]['ocupacion'][franja] = max(0, min(100, int(valor)))

    # Motivos: reemplazar por la lista completa recibida del panel.
    if 'motivos' in data:
        comment = cfg['motivos'].get('_comment', '')
        new_motivos = {}
        if comment:
            new_motivos['_comment'] = comment
        for m in (data['motivos'] or []):
            key = (m.get('key') or '').strip()
            if not key or key.startswith('_'):
                continue
            # Se parte del motivo que ya existia: el panel solo edita estos 6
            # campos, y reconstruir desde cero borraba los que no conoce
            # (solo_filtrado, solo_link, oculto, compuesto...) -- un guardado
            # desde el panel dejaba la instalacion de 2 h reservable en la web
            # y rompia el Estudio Integral.
            new_motivos[key] = {
                **(cfg['motivos'].get(key) or {}),
                'label':           m.get('label', ''),
                'especialidad':    m.get('especialidad', 'ortodoncia'),
                'id_reason':       str(m.get('id_reason', '')),
                'duracion_min':    max(5, int(m.get('duracion_min') or 15)),
                'urgencia':        bool(m.get('urgencia')),
                'notificar_agenda': bool(m.get('notificar_agenda')),
            }
        cfg['motivos'] = new_motivos

    # Especialidades: reemplazar por la lista recibida del panel.
    if 'especialidades' in data:
        comment = cfg['especialidades'].get('_comment', '')
        new_esp = {}
        if comment:
            new_esp['_comment'] = comment
        for e in (data['especialidades'] or []):
            key = (e.get('key') or '').strip()
            if not key:
                continue
            new_esp[key] = {'label': e.get('label', '')}
        cfg['especialidades'] = new_esp

    scheduling.save_config(cfg)
    return jsonify({'ok': True})

# ══════════════════════════════════════════════════════════════════════════════
# WHATSAPP — recordatorios automaticos (config + estado + prueba manual)
# ══════════════════════════════════════════════════════════════════════════════

@app.route('/api/whatsapp/config', methods=['GET'])
def get_whatsapp_config():
    """Protegido por ADMIN_TOKEN: toggles/hora de cada recordatorio."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    return jsonify({'ok': True, 'config': recordatorios_wa.load_config()})

@app.route('/api/whatsapp/config', methods=['POST'])
def set_whatsapp_config():
    """Guarda cambios parciales (activo/hora por tipo). Toma efecto de inmediato
    -- no requiere deploy, vive en el disco persistente."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.json or {}
    cfg = recordatorios_wa.save_config(data)
    return jsonify({'ok': True, 'config': cfg})

@app.route('/api/whatsapp/estado', methods=['GET'])
def get_whatsapp_estado():
    """Chequeo en vivo contra Meta (sin enviar mensajes) + timestamps del
    ultimo envio de cada tipo, para el indicador del panel."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    return jsonify({'ok': True, **recordatorios_wa.estado()})

@app.route('/api/whatsapp/boton-llamar', methods=['POST'])
def post_whatsapp_boton_llamar():
    """Muestra o esconde el boton de llamar del WhatsApp de la clinica.

    Body: {"mostrar": true|false}. Se hace por API y no por el Administrador de
    WhatsApp porque la pestana 'Llamadas' no aparece en cuentas bajo el limite
    de mensajeria que exige la Calling API (la de la clinica esta en TIER_250).
    """
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    datos = request.get_json(silent=True) or {}
    mostrar = bool(datos.get('mostrar'))
    try:
        r = wa_cloud.mostrar_boton_llamar(
            mostrar, api_version=(datos.get('api_version') or '').strip() or None)
    except wa_cloud.WhatsAppCloudError as e:
        return jsonify({'ok': False, 'error': str(e)}), 502
    return jsonify({'ok': True, 'mostrar': mostrar, 'respuesta': r.get('raw', r)})

@app.route('/api/whatsapp/diagnostico-llamadas', methods=['GET'])
def get_whatsapp_diagnostico_llamadas():
    """Por que NO aparece la pestana 'Llamadas' en el Administrador de WhatsApp.

    Meta la esconde si el numero no esta CONNECTED o si la cuenta no llega al
    limite de mensajeria que exige la Calling API. Nada de eso se ve en el panel
    justamente cuando la pestana falta, asi que se pregunta por API.
    """
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    return jsonify({'ok': True, **wa_cloud.diagnostico_llamadas()})

@app.route('/api/whatsapp/recordatorios/run', methods=['POST'])
def whatsapp_recordatorios_run():
    """Dispara manualmente una pasada de los 3 recordatorios (protegido por
    ADMIN_TOKEN). Sirve para probar la logica sin esperar la hora configurada
    -- ignora el toggle 'activo' de cada tipo para poder probarlos aunque
    esten apagados; SI respeta el registro anti-duplicados."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    cfg = scheduling.load_config()
    if not cfg['dentidesk']['enabled']:
        return jsonify({'ok': False, 'error': 'Modo demo: sin credenciales DentiDesk (enabled=false)'}), 400
    return jsonify({
        'ok': True,
        'semana': recordatorios_wa.enviar_recordatorios_semana(cfg),
        'dia': recordatorios_wa.enviar_recordatorios_dia(cfg),
        'inasistencia': recordatorios_wa.enviar_inasistencias(cfg),
    })

def _verificar_firma_meta(req):
    """Valida X-Hub-Signature-256 (HMAC-SHA256 del body crudo con WA_APP_SECRET).
    Sin esto, cualquiera que descubra la URL del webhook podria mandar un
    Confirmo/Anular falso y anular una cita real. Si WA_APP_SECRET no esta
    configurado, se rechaza TODO (fail-closed, no fail-open)."""
    secret = os.environ.get('WA_APP_SECRET', '').strip()
    if not secret:
        return False
    firma = req.headers.get('X-Hub-Signature-256', '')
    if not firma.startswith('sha256='):
        return False
    esperado = hmac.new(secret.encode('utf-8'), req.get_data(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(firma[len('sha256='):], esperado)

@app.route('/api/whatsapp/webhook', methods=['GET'])
def whatsapp_webhook_verify():
    """Handshake que exige Meta al configurar el webhook en su panel."""
    verify_token = os.environ.get('WA_VERIFY_TOKEN', '')
    if (verify_token and request.args.get('hub.mode') == 'subscribe'
            and request.args.get('hub.verify_token') == verify_token):
        return request.args.get('hub.challenge', ''), 200
    return 'Forbidden', 403

@app.route('/api/whatsapp/webhook', methods=['POST'])
def whatsapp_webhook_recibir():
    """Recibe los eventos de WhatsApp (botones tocados por el paciente).
    Responde 200 siempre y rapido -- si el procesamiento interno falla, se
    loguea pero NO se re-lanza (Meta reintenta agresivamente si no ve 200)."""
    if not _verificar_firma_meta(request):
        return jsonify({'ok': False, 'error': 'Firma invalida'}), 403
    data = request.get_json(silent=True) or {}
    try:
        webhook_wa.procesar_evento(data, scheduling.load_config())
    except Exception as e:
        print('[webhook whatsapp] error:', e)
    return jsonify({'ok': True})

# ══════════════════════════════════════════════════════════════════════════════

# ══════════════════════════════════════════════════════════════════════════════
# GALERÍA CLÍNICA — leer, agregar, eliminar, reordenar
# ══════════════════════════════════════════════════════════════════════════════

def _gallery_slides(soup):
    """Devuelve lista de {src, caption} de los slides del carrusel."""
    track = soup.find(id='galleryTrack')
    if not track:
        return []
    slides = []
    for slide in track.find_all(class_='gallery-slide'):
        img = slide.find('img')
        slides.append({
            'src':     img['src'] if img else '',
            'caption': slide.get('data-caption', ''),
        })
    return slides

def _gallery_write(soup, slides):
    """Reescribe los slides del carrusel y los onclick de los tags en index.html."""
    track = soup.find(id='galleryTrack')
    if not track:
        return
    track.clear()
    for i, s in enumerate(slides):
        slide_tag = soup.new_tag('div', attrs={'class': 'gallery-slide', 'data-caption': s['caption']})
        img_tag   = soup.new_tag('img', attrs={'src': s['src'], 'alt': s['caption']})
        slide_tag.append(img_tag)
        track.append(slide_tag)

    # Actualizar onclick de los tags que tenían galleryGoTo(...)
    # Buscamos divs clinic-feature que tengan onclick con galleryGoTo
    features = soup.select('.clinic-features .clinic-feature[onclick]')
    # Mapear caption → índice nuevo
    caption_to_idx = {s['caption']: i for i, s in enumerate(slides)}
    for feat in features:
        onclick = feat.get('onclick', '')
        # Extraer la caption que tenía este tag buscando el span
        span = feat.find('span')
        label = span.get_text(strip=True) if span else ''
        # Buscar si algún slide tiene caption que coincida con el label
        new_idx = next((caption_to_idx[c] for c in caption_to_idx
                        if label.lower() in c.lower() or c.lower() in label.lower()), None)
        if new_idx is not None:
            feat['onclick'] = f'galleryGoTo({new_idx})'

@app.route('/api/galeria', methods=['GET'])
def get_galeria():
    if EN_RENDER:
        return jsonify({'error': 'No disponible en producción'}), 403
    soup = read_html()
    return jsonify(_gallery_slides(soup))

@app.route('/api/galeria/agregar', methods=['POST'])
def agregar_foto_galeria():
    if EN_RENDER:
        return jsonify({'error': 'No disponible en producción'}), 403
    # Sube el archivo y lo inserta en el carrusel
    f       = request.files.get('file')
    caption = request.form.get('caption', '').strip()
    if not f or not caption:
        return jsonify({'ok': False, 'error': 'Faltan datos'})
    # Nombre de archivo seguro
    ext      = os.path.splitext(f.filename)[1].lower() or '.jpg'
    slug     = re.sub(r'[^a-z0-9-]', '', caption.lower().replace(' ', '-'))
    filename = f'clinica-{slug}{ext}'
    f.save(str(IMAGES / filename))
    soup   = read_html()
    slides = _gallery_slides(soup)
    slides.append({'src': f'images/{filename}', 'caption': caption})
    _gallery_write(soup, slides)
    write_html(soup)
    return jsonify({'ok': True, 'slides': slides})

@app.route('/api/galeria/eliminar', methods=['POST'])
def eliminar_foto_galeria():
    if EN_RENDER:
        return jsonify({'error': 'No disponible en producción'}), 403
    data  = request.json
    idx   = data.get('idx')
    soup  = read_html()
    slides = _gallery_slides(soup)
    if idx is None or not (0 <= idx < len(slides)):
        return jsonify({'ok': False, 'error': 'Índice inválido'})
    slides.pop(idx)
    _gallery_write(soup, slides)
    write_html(soup)
    return jsonify({'ok': True, 'slides': slides})

@app.route('/api/galeria/renombrar', methods=['POST'])
def renombrar_foto_galeria():
    if EN_RENDER:
        return jsonify({'error': 'No disponible en producción'}), 403
    data    = request.json
    idx     = data.get('idx')
    caption = (data.get('caption') or '').strip()
    if idx is None or not caption:
        return jsonify({'ok': False, 'error': 'Faltan datos'})
    soup   = read_html()
    slides = _gallery_slides(soup)
    if not (0 <= idx < len(slides)):
        return jsonify({'ok': False, 'error': 'Índice inválido'})
    slides[idx]['caption'] = caption
    _gallery_write(soup, slides)
    write_html(soup)
    return jsonify({'ok': True, 'slides': slides})

@app.route('/api/galeria/reordenar', methods=['POST'])
def reordenar_galeria():
    if EN_RENDER:
        return jsonify({'error': 'No disponible en producción'}), 403
    data   = request.json        # {'orden': [2, 0, 1, 3, ...]}
    orden  = data.get('orden', [])
    soup   = read_html()
    slides = _gallery_slides(soup)
    if sorted(orden) != list(range(len(slides))):
        return jsonify({'ok': False, 'error': 'Orden inválido'})
    slides = [slides[i] for i in orden]
    _gallery_write(soup, slides)
    write_html(soup)
    return jsonify({'ok': True, 'slides': slides})

# ══════════════════════════════════════════════════════════════════════════════

# ══════════════════════════════════════════════════════════════════════════════
# ASISTENTE F2 — confirmar una cita puntual al instante
# ══════════════════════════════════════════════════════════════════════════════

def _enmascarar_email(email):
    """ma***@gm***.cl — mismo criterio que pacientes.display()."""
    if not email or '@' not in email:
        return email or ''
    local, domain = email.split('@', 1)
    def mask(s, keep=2):
        return s[:keep] + '***' if len(s) > keep else s
    parts = domain.rsplit('.', 1)
    dom_masked = mask(parts[0], 2) + ('.' + parts[1] if len(parts) > 1 else '')
    return mask(local, 2) + '@' + dom_masked


@app.route('/api/reporte/evoluciones', methods=['POST'])
def reporte_evoluciones():
    """Recibe el reporte diario de revision de evoluciones (generado por el
    sistema local de las 6:15) y lo envia por email al destinatario fijo
    (env REPORTE_EVOLUCIONES_EMAIL, default alberto@delreal.cl).

    Body JSON: { "asunto": "...", "html": "..." }
    El destinatario NO viene en el body (no es un relay abierto).
    Protegido por ADMIN_TOKEN."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.json or {}
    asunto = (data.get('asunto') or '').strip()
    html = (data.get('html') or '').strip()
    if not asunto or not html:
        return jsonify({'ok': False, 'error': 'Faltan asunto o html'}), 400
    if notify.enviar_reporte_evoluciones(asunto, html):
        return jsonify({'ok': True})
    return jsonify({'ok': False, 'error': 'SMTP no configurado o fallo el envio'}), 502


@app.route('/api/reporte/evoluciones-rodrigo', methods=['POST'])
def reporte_evoluciones_rodrigo():
    """Recibe el reporte diario de fichas SIN evolucion escrita del Dr. Rodrigo
    Oyonarte y lo envia por email al destinatario fijo (env
    REPORTE_EVOLUCIONES_RODRIGO_EMAIL, default royonarte@miuandes.cl). Solo
    lista de fichas faltantes, sin seccion de oportunidades de contacto.

    Body JSON: { "asunto": "...", "html": "..." }
    El destinatario NO viene en el body (no es un relay abierto).
    Protegido por ADMIN_TOKEN."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.json or {}
    asunto = (data.get('asunto') or '').strip()
    html = (data.get('html') or '').strip()
    if not asunto or not html:
        return jsonify({'ok': False, 'error': 'Faltan asunto o html'}), 400
    if notify.enviar_reporte_evoluciones_rodrigo(asunto, html):
        return jsonify({'ok': True})
    return jsonify({'ok': False, 'error': 'SMTP no configurado o fallo el envio'}), 502


@app.route('/api/reporte/alineadores', methods=['POST'])
def reporte_alineadores():
    """Recibe el reporte de pacientes con alineadores (Digitrack/Invisalign) con
    9+ meses de tratamiento agendados para el dia siguiente, y lo envia por email
    al destinatario fijo (env REPORTE_ALINEADORES_EMAIL, default
    recepcion@ortodonciarichard.cl). Aviso anticipado de la politica de cuota
    mensual tras 12 meses de tratamiento.

    Body JSON: { "asunto": "...", "html": "..." }
    El destinatario NO viene en el body (no es un relay abierto).
    Protegido por ADMIN_TOKEN."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.json or {}
    asunto = (data.get('asunto') or '').strip()
    html = (data.get('html') or '').strip()
    if not asunto or not html:
        return jsonify({'ok': False, 'error': 'Faltan asunto o html'}), 400
    if notify.enviar_reporte_alineadores(asunto, html):
        return jsonify({'ok': True})
    return jsonify({'ok': False, 'error': 'SMTP no configurado o fallo el envio'}), 502


@app.route('/api/asistente/confirmar-cita', methods=['POST'])
def asistente_confirmar_cita():
    """
    Envía la confirmación de una cita puntual al instante (sin esperar el barrido).
    Llamado por el asistente F2 desde el navegador de la secretaria.

    Body JSON: { "id_agenda": "13350327", "fecha": "2026-06-26", "canal": "email"|"whatsapp" }
    "canal" es opcional: si no se manda, es automatico (email, con WhatsApp de
    respaldo) — igual que el agendamiento online. Si se manda, la secretaria
    eligio el canal a mano desde el panel F2 y se fuerza ese unico canal.
    Protegido por ADMIN_TOKEN (mismo patrón que el resto de endpoints sensibles).

    Flujo:
      1. Trae las citas del día desde DentiDesk (getAgendaDay, con caché).
      2. Localiza la cita por IdAgenda.
      3. Valida que no esté inactiva (cancelada, atendida, etc.) y que tenga el
         dato que exige el canal elegido (email para 'email'/automatico,
         telefono para 'whatsapp').
      4. Llama a notify.enviar_confirmacion() con ese canal.
      5. Marca la cita como enviada (marcar_enviada) para que el barrido no la reenvíe.
      6. Devuelve { ok, canal, email_enmascarado } o { ok: false, error }.
    """
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403

    data = request.json or {}
    id_agenda = str(data.get('id_agenda', '')).strip()
    fecha_str  = (data.get('fecha') or '').strip()
    canal = (data.get('canal') or '').strip().lower() or None

    if not id_agenda:
        return jsonify({'ok': False, 'error': 'Falta id_agenda'}), 400
    if canal not in (None, 'email', 'whatsapp'):
        return jsonify({'ok': False, 'error': f'Canal no válido: {canal}'}), 400
    try:
        fecha = datetime.strptime(fecha_str, '%Y-%m-%d').date()
    except (ValueError, TypeError):
        return jsonify({'ok': False, 'error': 'Fecha inválida (esperado YYYY-MM-DD)'}), 400

    cfg = scheduling.load_config()

    # Modo mock (sin credenciales DentiDesk): confirmar con datos simulados
    if not cfg['dentidesk']['enabled']:
        import confirmaciones
        confirmaciones.marcar_enviada(id_agenda)
        return jsonify({
            'ok': True, 'mock': True,
            'canal': canal or 'email',
            'email_enmascarado': 'pa***@co***.cl',
            'mensaje': 'Modo demo: sin credenciales DentiDesk (enabled=false)',
        })

    # Traer la agenda del día FRESCA (sin caché). El asistente F2 se usa justo
    # después de editar/guardar la cita en DentiDesk; con caché podríamos leer
    # datos viejos (sin el email recién agregado) o no ver una cita recién creada.
    try:
        citas_dia = dentidesk._get_agenda_day(cfg, fecha, force=True)
    except Exception as e:
        return jsonify({'ok': False, 'error': f'Error al consultar DentiDesk: {e}'}), 502

    # Buscar la cita por IdAgenda
    cita_raw = next(
        (c for c in citas_dia if str(c.get('IdAgenda', '')) == id_agenda),
        None
    )
    if not cita_raw:
        return jsonify({'ok': False, 'error': f'No se encontró la cita {id_agenda} en la agenda del {fecha_str}'}), 404

    # Validar que no esté inactiva (cancelada, atendida, etc.)
    estado = (cita_raw.get('Status') or '').lower()
    if any(s in estado for s in dentidesk._ESTADOS_INACTIVOS):
        return jsonify({'ok': False, 'error': f'La cita está en estado "{cita_raw.get("Status")}" — no se envía confirmación'}), 409

    # Email. Prioridad: el de DentiDesk (recién guardado); si la cita no lo
    # tiene, usar el que el asistente leyó del modal (data['email']) como
    # respaldo. Esto cubre el caso de una cita antigua a la que recién se le
    # agregó el email en el modal y el cambio aún no se refleja del lado servidor.
    email = (cita_raw.get('PatientEmail') or '').strip()
    if '@' not in email:
        email = (data.get('email') or '').strip()
    telefono = (cita_raw.get('Phone') or '').strip()

    # El dato requerido depende del canal que la secretaria eligió en F2
    # (automatico/'email' necesitan email; 'whatsapp' necesita telefono).
    if canal == 'whatsapp':
        if not telefono:
            return jsonify({'ok': False, 'error': 'La cita no tiene teléfono registrado. Agrégalo en DentiDesk, guarda, y vuelve a intentar.'}), 409
    else:
        if '@' not in email or '.' not in email:
            return jsonify({'ok': False, 'error': 'La cita no tiene email registrado. Agrégalo en DentiDesk, guarda, y vuelve a intentar.'}), 409

    # Armar el dict para notify.enviar_confirmacion()
    import pacientes as _pacientes
    nombres_raw, _ = _pacientes._split_nombre(cita_raw.get('PatientName', ''))
    nombre = nombres_raw or 'Paciente'

    try:
        fch = datetime.strptime(cita_raw.get('Date', fecha_str), '%Y-%m-%d').date()
    except ValueError:
        fch = fecha

    cita_dict = {
        'nombre':        nombre,
        'telefono':      telefono,
        'email':         email,
        'fecha':         fch,
        'fecha_legible': _fecha_legible(fch),
        'hora':          (cita_raw.get('time') or '')[:5],
        'doctor_nombre': (cita_raw.get('ProfessionalName') or '').strip(),
        'motivo_label':  (cita_raw.get('Reason') or 'Cita').strip(),
        'dur_min':       int(cita_raw.get('duration') or 30),
        'id_agenda':     id_agenda,
        'rut':           (cita_raw.get('PatientDocument') or '').strip(),
    }

    # canal=None -> automatico (email, con WhatsApp de respaldo); si la
    # secretaria eligio uno en F2, se fuerza ese unico canal.
    # Primera consulta: usa la plantilla con video. Si la secretaria NO eligio
    # canal, se manda por ambos para que el video efectivamente salga (con el
    # automatico el email tapa al WhatsApp). Si eligio uno, se respeta.
    es_primera = dentidesk.es_primera_consulta(cfg, cita_raw.get('Reason'))
    resultado = notify.enviar_confirmacion(
        cita_dict, cfg,
        canal=('ambos' if (es_primera and not canal) else canal),
        primera=es_primera)

    # Marcar como enviada para que el barrido de 4 ciclos no la reenvíe
    if resultado.get('ok'):
        import confirmaciones
        confirmaciones.marcar_enviada(id_agenda)

    return jsonify({
        'ok':               resultado.get('ok', False),
        'canal':            resultado.get('canal'),
        'email_enmascarado': _enmascarar_email(email),
        'error':            resultado.get('error'),
        'cita': {
            'nombre':   nombre,
            'fecha':    fch.isoformat(),
            'hora':     cita_dict['hora'],
            'doctor':   cita_dict['doctor_nombre'],
            'motivo':   cita_dict['motivo_label'],
        }
    })


# ══════════════════════════════════════════════════════════════════════════════
# RECAPTACION — recordatorio de control (recordatorios_wa.py escanea solo;
# aca la secretaria dispara UN envio puntual desde la ULTIMA cita del
# paciente, abierta en DentiDesk con F2)
# ══════════════════════════════════════════════════════════════════════════════

def _resolver_cita_recordatorio_control(cfg, id_agenda, fecha, fecha_str):
    """Logica COMPARTIDA por el envio inmediato (asistente_recordatorio_control)
    y el envio PROGRAMADO (asistente_recordatorio_control_programar): trae la
    cita fresca de DentiDesk (o la simula en modo mock), saca rut/nombre/
    doctor/telefono y valida que el telefono sea un celular chileno.

    Devuelve (datos, None) si todo OK, o (None, (response, status)) si hay
    que cortar ahi mismo -- el llamador solo necesita "if err: return err".
    """
    import pacientes as _pacientes

    # Modo mock (sin credenciales DentiDesk): cita simulada -- evita llamar a
    # _get_agenda_day sin credenciales reales. Las guardas de recaptacion
    # basadas en registro (no_molestar/enviado_reciente) SI corren normal en
    # este modo -- son locales, no dependen de DentiDesk.
    if not cfg['dentidesk']['enabled']:
        rut = f'MOCK{id_agenda}'
        nombre = 'Paciente'
        doctor = 'Dr. Patricio Vial'
        telefono = '+56 9 1111 2222'
    else:
        try:
            citas_dia = dentidesk._get_agenda_day(cfg, fecha, force=True)
        except Exception as e:
            return None, (jsonify({'ok': False, 'error': f'Error al consultar DentiDesk: {e}'}), 502)

        cita_raw = next(
            (c for c in citas_dia if str(c.get('IdAgenda', '')) == id_agenda),
            None
        )
        if not cita_raw:
            return None, (jsonify({'ok': False, 'error': f'No se encontró la cita {id_agenda} en la agenda del {fecha_str}'}), 404)

        rut = (cita_raw.get('PatientDocument') or '').strip()
        nombres_raw, _ = _pacientes._split_nombre(cita_raw.get('PatientName', ''))
        nombre = nombres_raw or 'Paciente'
        doctor = (cita_raw.get('ProfessionalName') or '').strip()
        telefono = (cita_raw.get('Phone') or '').strip()

    # Telefono: celular chileno E.164 sin '+' (569XXXXXXXX, 11 digitos). Dato
    # objetivamente invalido -- ni forzar lo salta (puede_forzar: False).
    tel_norm = wa_cloud._normalizar_telefono(telefono)
    if len(tel_norm) != 11 or not tel_norm.startswith('569'):
        return None, (jsonify({
            'ok': False,
            'error': 'La cita no tiene un celular chileno válido registrado (formato 9XXXXXXXX). Agrégalo en DentiDesk, guarda, y vuelve a intentar.',
            'puede_forzar': False,
        }), 400)

    return {'rut': rut, 'nombre': nombre, 'doctor': doctor, 'telefono': telefono}, None


@app.route('/api/asistente/recordatorio-control', methods=['POST'])
def asistente_recordatorio_control():
    """
    Envia el recordatorio de control (recaptacion) de un paciente que dejo de
    venir. Llamado por el asistente F2 con la ULTIMA cita del paciente abierta
    en DentiDesk -- todos los datos (telefono, nombre, doctor) salen de esa
    cita, no hay escaneo.

    Body JSON: { "id_agenda": "13350327", "fecha": "2026-04-01", "forzar": false }
    "forzar" (opcional): salta las guardas ya_tiene_hora / enviado_reciente,
    pero NUNCA no_molestar ni la validacion de telefono -- esas dos son
    objetivas (dato invalido / decision explicita de no contactar), no
    "por si las dudas".
    Protegido por ADMIN_TOKEN (mismo patron que asistente_confirmar_cita).

    Flujo:
      1. Trae la cita del dia desde DentiDesk (getAgendaDay, FRESCA, force=True)
         -- misma razon que asistente_confirmar_cita: F2 se usa justo despues
         de abrir/revisar la cita, no hay que arriesgarse a cache vieja.
      2. Localiza la cita por IdAgenda; saca telefono/nombre/doctor/RUT.
      3. Valida el telefono (celular chileno, 569XXXXXXXX) -- si no, 400.
      4. recaptacion.evaluar(rut) -- salvo forzar, cualquier guarda bloquea
         (409); con forzar, solo no_molestar sigue bloqueando.
      5. Envia con notify.enviar_recordatorio_control() y, si sale ok,
         recaptacion.marcar_enviado() (no se marca si el envio fallo -- asi
         un reintento no queda contaminado por un "enviado" que no llego).
      6. Devuelve { ok, telefono_enmascarado, nombre, doctor, fecha_legible }
         (+ 'advertencia' si la fecha de la cita es futura -- no bloquea, es
         un dato raro para un recordatorio de CONTROL pero no un error).
    """
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403

    data = request.json or {}
    id_agenda = str(data.get('id_agenda', '')).strip()
    fecha_str = (data.get('fecha') or '').strip()
    forzar = bool(data.get('forzar', False))

    if not id_agenda:
        return jsonify({'ok': False, 'error': 'Falta id_agenda'}), 400
    try:
        fecha = datetime.strptime(fecha_str, '%Y-%m-%d').date()
    except (ValueError, TypeError):
        return jsonify({'ok': False, 'error': 'Fecha inválida (esperado YYYY-MM-DD)'}), 400

    cfg = scheduling.load_config()
    import pacientes as _pacientes

    datos, err = _resolver_cita_recordatorio_control(cfg, id_agenda, fecha, fecha_str)
    if err:
        return err
    rut, nombre, doctor, telefono = datos['rut'], datos['nombre'], datos['doctor'], datos['telefono']

    advertencia = None
    if fecha > fechas.hoy_chile():
        advertencia = 'La fecha de la cita de origen es futura -- verifica que sea la cita correcta.'

    # recaptacion.evaluar() siempre corre (para saber si no_molestar aplica);
    # con forzar=True se ignoran las otras dos guardas.
    bloqueo = recaptacion.evaluar(rut)
    if bloqueo and (not forzar or bloqueo['motivo'] == 'no_molestar'):
        return jsonify({'ok': False, **bloqueo}), 409

    fecha_legible = recaptacion.fecha_legible_larga(fecha)
    cita_dict = {
        'nombre': nombre,
        'telefono': telefono,
        'doctor_nombre': doctor,
        'fecha_legible': fecha_legible,
        'fecha': fecha.isoformat(),
        'id_agenda': id_agenda,
        'rut': rut,
    }
    resultado = notify.enviar_recordatorio_control(cita_dict)
    if not resultado.get('ok'):
        return jsonify({'ok': False, 'error': resultado.get('error') or 'No se pudo enviar el WhatsApp'}), 502

    recaptacion.marcar_enviado(rut, id_agenda, doctor, nombre)

    respuesta = {
        'ok': True,
        'telefono_enmascarado': _pacientes.enmascarar_telefono(telefono),
        'nombre': nombre,
        'doctor': doctor,
        'fecha_legible': fecha_legible,
    }
    if advertencia:
        respuesta['advertencia'] = advertencia
    return jsonify(respuesta)


@app.route('/api/asistente/nps-override', methods=['POST'])
def asistente_nps_override():
    """F2: la asistente decide, para la cita abierta en DentiDesk, si se envia
    o NO la encuesta de satisfaccion (NPS) por esa cita.
      accion 'no_enviar' -> bloquea esta cita: el barrido nunca le manda.
      accion 'enviar'    -> fuerza el envio tras el tiempo planificado
                            (horas_despues + ventana horaria), aunque el
                            automatico no la habria tomado (motivo no-hito,
                            cooldown). Respeta 'no molestar'; salta la
                            elegibilidad por tipo y el cooldown.
    Body JSON: { id_agenda, fecha: 'YYYY-MM-DD', accion }. Resuelve la cita
    FRESCA de DentiDesk (telefono/nombre/doctor/hora/duracion) y guarda el
    override -- mismo criterio de lectura fresca que asistente_confirmar_cita.
    Protegido por ADMIN_TOKEN."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403

    data = request.json or {}
    id_agenda = str(data.get('id_agenda', '')).strip()
    fecha_str = (data.get('fecha') or '').strip()
    accion = (data.get('accion') or '').strip()

    if not id_agenda:
        return jsonify({'ok': False, 'error': 'Falta id_agenda'}), 400
    if accion not in ('enviar', 'no_enviar'):
        return jsonify({'ok': False, 'error': 'accion invalida (enviar|no_enviar)'}), 400
    try:
        fecha = datetime.strptime(fecha_str, '%Y-%m-%d').date()
    except (ValueError, TypeError):
        return jsonify({'ok': False, 'error': 'Fecha inválida (esperado YYYY-MM-DD)'}), 400

    cfg = scheduling.load_config()
    import pacientes as _pacientes
    c = None
    try:
        c = dentidesk.info_cita(cfg, id_agenda, fecha)
    except Exception as e:
        print('[nps-override] no se pudo leer la cita:', e)

    telefono = nombre = doctor = rut = hora_cita = ''
    duracion = 0
    if c:
        telefono = (c.get('Phone') or '').strip()
        nombres, _ = _pacientes._split_nombre(c.get('PatientName') or '')
        nombre = nombres or ''
        doctor = (c.get('ProfessionalName') or '').strip()
        rut = dentidesk.limpiar_rut(str(c.get('PatientDocument') or ''))
        hora_cita = (c.get('time') or '')[:5]
        try:
            duracion = int(c.get('duration') or 0)
        except (TypeError, ValueError):
            duracion = 0

    # 'enviar' necesita telefono (si no, no hay a quien mandarle); 'no_enviar'
    # basta con el id_agenda (es un bloqueo, no un envio).
    if accion == 'enviar' and not telefono:
        return jsonify({'ok': False,
                        'error': 'La cita no tiene teléfono registrado (no se puede programar el envío)'}), 400

    nps.registrar_override(id_agenda, accion, rut=rut, telefono=telefono,
                            nombre=nombre, doctor=doctor,
                            fecha_cita=fecha.isoformat(), hora_cita=hora_cita,
                            duracion=duracion)

    resp = {'ok': True, 'accion': accion, 'nombre': nombre, 'doctor': doctor}
    if telefono:
        resp['telefono_enmascarado'] = _pacientes.enmascarar_telefono(telefono)
    return jsonify(resp)


@app.route('/api/recaptacion/config', methods=['GET'])
def get_recaptacion_config():
    """Protegido por ADMIN_TOKEN: dias_minimos_reenvio."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    return jsonify({'ok': True, 'config': recaptacion.load_config()})


@app.route('/api/recaptacion/config', methods=['POST'])
def set_recaptacion_config():
    """Guarda cambios parciales (dias_minimos_reenvio). Toma efecto de
    inmediato -- no requiere deploy, vive en el disco persistente."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.json or {}
    cfg = recaptacion.save_config(data)
    return jsonify({'ok': True, 'config': cfg})


@app.route('/api/recaptacion/historial', methods=['GET'])
def get_recaptacion_historial():
    """Envios de recordatorio de control, mas reciente primero (para la
    pestania del panel)."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    limite = request.args.get('limite', 100, type=int)
    # Las dos listas viajan juntas a proposito: la pestania del panel pinta el
    # historial y la lista de "no molestar" en la misma card, con una sola
    # llamada (mismo criterio que el resto del panel remoto).
    return jsonify({'ok': True,
                    'envios': recaptacion.historial(limite),
                    'no_molestar': recaptacion.lista_no_molestar()})


@app.route('/api/recaptacion/no-molestar', methods=['POST'])
def set_recaptacion_no_molestar():
    """Agrega o quita un RUT de la lista de 'no molestar' (nunca recibe
    recordatorio de control, ni con forzar). Body: {rut, quitar?: bool}."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.json or {}
    rut = (data.get('rut') or '').strip()
    if not rut:
        return jsonify({'ok': False, 'error': 'Falta rut'}), 400
    if data.get('quitar'):
        lista = recaptacion.quitar_no_molestar(rut)
    else:
        lista = recaptacion.agregar_no_molestar(rut)
    return jsonify({'ok': True, 'no_molestar': lista})


@app.route('/api/asistente/recordatorio-control/programar', methods=['POST'])
def asistente_recordatorio_control_programar():
    """
    Programa el recordatorio de control para una fecha FUTURA en vez de
    mandarlo al instante -- el envio real lo hace el scheduler
    (_loop_recaptacion_programados) el dia elegido, a la hora
    'hora_envio_programados' (panel).

    Body JSON: { "id_agenda", "fecha" (de la cita de ORIGEN), "fecha_programada"
    (YYYY-MM-DD, hoy o futura), "forzar": false }

    Reusa _resolver_cita_recordatorio_control (misma logica que el envio
    inmediato: cita fresca de DentiDesk + validacion de telefono) y
    recaptacion.evaluar() con el mismo formato de bloqueo 409 -- la secretaria
    ve la MISMA advertencia ya tenga hora o se le haya mandado hace poco, solo
    que aca ademas puede forzar la PROGRAMACION (el reintento de verdad, el
    que importa, ocurre igual el dia del envio -- ver
    _procesar_programados_vencidos).
    """
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403

    data = request.json or {}
    id_agenda = str(data.get('id_agenda', '')).strip()
    fecha_str = (data.get('fecha') or '').strip()
    fecha_programada_str = (data.get('fecha_programada') or '').strip()
    forzar = bool(data.get('forzar', False))

    if not id_agenda:
        return jsonify({'ok': False, 'error': 'Falta id_agenda'}), 400
    try:
        fecha = datetime.strptime(fecha_str, '%Y-%m-%d').date()
    except (ValueError, TypeError):
        return jsonify({'ok': False, 'error': 'Fecha inválida (esperado YYYY-MM-DD)'}), 400
    try:
        fecha_programada = datetime.strptime(fecha_programada_str, '%Y-%m-%d').date()
    except (ValueError, TypeError):
        return jsonify({'ok': False, 'error': 'Fecha programada inválida (esperado YYYY-MM-DD)'}), 400
    if fecha_programada < fechas.hoy_chile():
        return jsonify({'ok': False, 'error': 'La fecha programada no puede ser anterior a hoy'}), 400

    cfg = scheduling.load_config()
    datos, err = _resolver_cita_recordatorio_control(cfg, id_agenda, fecha, fecha_str)
    if err:
        return err
    rut, nombre, doctor, telefono = datos['rut'], datos['nombre'], datos['doctor'], datos['telefono']

    # Misma guarda que el envio inmediato: corre SIEMPRE (para detectar
    # no_molestar), y con forzar solo se saltan las otras dos.
    bloqueo = recaptacion.evaluar(rut)
    if bloqueo and (not forzar or bloqueo['motivo'] == 'no_molestar'):
        return jsonify({'ok': False, **bloqueo}), 409

    import pacientes as _pacientes
    recaptacion.programar(rut, id_agenda, fecha.isoformat(), doctor, nombre, fecha_programada_str)

    return jsonify({
        'ok': True,
        'fecha_programada': fecha_programada_str,
        'nombre': nombre,
        'doctor': doctor,
        'telefono_enmascarado': _pacientes.enmascarar_telefono(telefono),
    })


@app.route('/api/recaptacion/programados', methods=['GET'])
def get_recaptacion_programados():
    """Lista completa de programados (pendiente/enviado/anulado/omitido) para
    la pestania del panel."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    return jsonify({'ok': True, 'programados': recaptacion.listar_programados()})


@app.route('/api/recaptacion/programados/anular', methods=['POST'])
def anular_recaptacion_programado():
    """Anula un recordatorio programado (body: {id}). 404 si no existe o ya
    no esta pendiente (no tiene sentido 'anular' algo ya enviado/omitido)."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.json or {}
    id_ = (data.get('id') or '').strip()
    if not id_:
        return jsonify({'ok': False, 'error': 'Falta id'}), 400
    if not recaptacion.anular_programado(id_):
        return jsonify({'ok': False, 'error': 'No se encontró un programado pendiente con ese id'}), 404
    return jsonify({'ok': True})


# ══════════════════════════════════════════════════════════════════════════════
# CONSENTIMIENTOS INFORMADOS — firma digital (celular o tablet de recepción)
# ══════════════════════════════════════════════════════════════════════════════

import consentimientos


def _check_kiosk_token():
    """Protege los endpoints que usa la tablet de recepción. Token propio
    (KIOSK_TOKEN), distinto de ADMIN_TOKEN: la tablet no debe tener el mismo
    nivel de acceso que el panel admin. Sin KIOSK_TOKEN configurado (dev local)
    se permite, igual que _check_admin_token."""
    # Solo header (no ?kiosk_token= en la URL). Tiempo constante. En Render,
    # sin KIOSK_TOKEN se rechaza.
    return secretos.token_ok('KIOSK_TOKEN', request.headers.get('X-Kiosk-Token'))


@app.route('/consentimiento')
def consentimiento_page():
    return send_from_directory('.', 'consentimiento.html')


@app.route('/consentimiento/imprimir')
@rate_limit('20 per minute')
def consentimiento_pdf_blanco():
    """Versión 'en blanco' del consentimiento (sin datos de paciente), con el
    mismo estilo gráfico del formulario web, para que la clínica la imprima y
    la tenga disponible en recepción. No lleva datos personales — no requiere
    token ni ADMIN_TOKEN (mismo texto que cualquiera puede leer en /consentimiento)."""
    from flask import send_file
    tipo = request.args.get('tipo', 'ortodoncia')
    if tipo not in consentimientos.TIPOS_DOCUMENTO:
        return jsonify({'ok': False, 'error': 'tipo de documento desconocido'}), 400
    buf = consentimientos.generar_pdf_blanco(tipo)
    return send_file(buf, mimetype='application/pdf', as_attachment=False,
                     download_name=f'consentimiento-{tipo}-en-blanco.pdf')


@app.route('/api/consentimiento/datos', methods=['GET'])
@rate_limit('30 per minute')
def consentimiento_datos():
    """Prellenado para el modo celular: valida el token del link y devuelve
    nombre/RUT del paciente (sin email ni teléfono — datos_paciente() es la
    versión segura para exponer en un endpoint sin autenticación de admin)."""
    token = request.args.get('token', '')
    info = consentimientos.validar_token(token)
    if not info:
        return jsonify({'ok': False, 'error': 'Link inválido o vencido'}), 400
    datos = consentimientos.datos_paciente(info['rut'])
    if not datos:
        return jsonify({'ok': False, 'error': 'Paciente no encontrado'}), 404
    return jsonify({'ok': True, **datos, 'tipo': info['tipo']})


@app.route('/api/consentimiento/tablet/buscar', methods=['GET'])
@rate_limit('20 per minute')
def consentimiento_tablet_buscar():
    """Búsqueda manual por RUT en la tablet de recepción (walk-up, sin que la
    secretaria haya disparado un envío desde F2 primero)."""
    if not _check_kiosk_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    datos = consentimientos.datos_paciente(request.args.get('rut', ''))
    if not datos:
        return jsonify({'ok': False, 'error': 'No se encontró un paciente con ese RUT'}), 404
    return jsonify({'ok': True, **datos})


@app.route('/api/consentimiento/tablet/cola', methods=['GET'])
def consentimiento_tablet_cola():
    """Polling de la tablet: si la secretaria empujó un consentimiento desde F2
    (canal='tablet'), aquí aparece {rut, tipo, id} para que la tablet salte
    directo a la pantalla de confirmación de identidad."""
    if not _check_kiosk_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    return jsonify({'ok': True, 'item': consentimientos.obtener_cola_tablet()})


@app.route('/api/consentimiento/enviar', methods=['POST'])
@rate_limit('30 per minute')
def consentimiento_enviar():
    """Disparado desde el asistente F2. Body: {rut, tipo, canal}.
    canal: 'mail' | 'whatsapp' | 'tablet'. Protegido por ADMIN_TOKEN (mismo
    patrón que /api/asistente/confirmar-cita)."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403

    data = request.json or {}
    rut = (data.get('rut') or '').strip()
    tipo = (data.get('tipo') or 'ortodoncia').strip()
    canal = (data.get('canal') or '').strip()
    id_agenda = str(data.get('id_agenda', '')).strip()
    fecha_str = (data.get('fecha') or '').strip()
    if canal not in ('mail', 'whatsapp', 'tablet'):
        return jsonify({'ok': False, 'error': "canal debe ser 'mail', 'whatsapp' o 'tablet'"}), 400
    if tipo not in consentimientos.TIPOS_DOCUMENTO:
        return jsonify({'ok': False, 'error': f'tipo de documento desconocido: {tipo}'}), 400

    cfg = scheduling.load_config()
    import pacientes as _pacientes

    # Contacto del paciente: preferir DentiDesk FRESCO (via id_agenda+fecha, igual
    # que /confirmar-cita) para tomar telefono/email recien agregados en la ficha;
    # si no se puede, caer a la base local (que se sincroniza 2x/dia). Antes solo
    # usaba la base local -> si el dato era recien agregado, fallaba.
    rec = None
    if id_agenda and fecha_str and cfg['dentidesk']['enabled']:
        try:
            _fecha = datetime.strptime(fecha_str, '%Y-%m-%d').date()
            _cita = next((c for c in dentidesk._get_agenda_day(cfg, _fecha, force=True)
                          if str(c.get('IdAgenda', '')) == id_agenda), None)
            if _cita:
                _nom, _ape = _pacientes._split_nombre(_cita.get('PatientName', ''))
                rec = {'nombres': _nom, 'apellidos': _ape,
                       'email': (_cita.get('PatientEmail') or '').strip(),
                       'telefono': (_cita.get('Phone') or '').strip()}
                if not rut:
                    rut = _pacientes._limpiar_rut(str(_cita.get('PatientDocument', '')))
        except Exception as e:
            app.logger.warning('consentimiento: no se pudo leer DentiDesk fresco (%s); uso base local', e)

    if rec is None:
        rec = _pacientes.lookup(rut)
    if not rec:
        return jsonify({'ok': False, 'error': 'Paciente no encontrado. Verifica el RUT en DentiDesk.'}), 404
    if not rut:
        return jsonify({'ok': False, 'error': 'Falta el RUT del paciente'}), 400

    # Reutiliza el consentimiento pendiente del mismo rut+tipo si lo hay (ver
    # consentimientos.obtener_o_crear_registro): reenviar el link no debe dejar
    # un duplicado que quede huerfano cuando el paciente firme cualquiera.
    consent_id, reutilizado = consentimientos.obtener_o_crear_registro(rut, tipo, canal)

    if canal == 'tablet':
        consentimientos.poner_en_cola_tablet(rut, tipo, consent_id)
        return jsonify({'ok': True, 'canal': 'tablet', 'id': consent_id,
                        'reutilizado': reutilizado})

    token = consentimientos.generar_token(rut, tipo, consent_id)
    link = f"{request.url_root.rstrip('/')}/consentimiento?token={token}"
    tipo_label = consentimientos.TIPOS_DOCUMENTO[tipo]
    resultado = notify.enviar_link_consentimiento(rec, link, canal, tipo_label)
    return jsonify({'ok': resultado.get('ok', False), 'canal': resultado.get('canal', canal),
                    'id': consent_id, 'reutilizado': reutilizado,
                    'error': resultado.get('error')})


@app.route('/api/consentimiento/firmar', methods=['POST'])
@rate_limit('10 per minute')
def consentimiento_firmar():
    """Recibe la firma desde consentimiento.html (celular o tablet), genera el
    PDF y marca el registro como firmado.

    Modo celular: body incluye 'token' (del link recibido por mail/WhatsApp).
    Modo tablet: sin token — requiere KIOSK_TOKEN. Si 'id' viene seteado (la
    tablet lo tomó de la cola, empujada por F2) se usa ese registro; si no
    (walk-up manual en la tablet), se crea un registro nuevo canal='tablet'."""
    data = request.json or {}
    token = data.get('token', '')

    if token:
        info = consentimientos.validar_token(token)
        if not info:
            return jsonify({'ok': False, 'error': 'Link inválido o vencido'}), 400
        rut, tipo, consent_id = info['rut'], info['tipo'], info['id']
        de_cola = False
    else:
        if not _check_kiosk_token():
            return jsonify({'ok': False, 'error': 'No autorizado'}), 403
        rut = (data.get('rut') or '').strip()
        tipo = (data.get('tipo') or 'ortodoncia').strip()
        consent_id = data.get('id') or None
        de_cola = bool(consent_id)
        if not consent_id:
            consent_id = consentimientos.crear_registro(rut, tipo, 'tablet')

    # Validar tipo SIEMPRE (no solo en /enviar): en modo tablet 'tipo' viene del
    # body sin firmar. Sin esto, un valor arbitrario se guardaría en el registro
    # y el panel admin lo renderizaría → XSS almacenado contra la sesión admin.
    if tipo not in consentimientos.TIPOS_DOCUMENTO:
        return jsonify({'ok': False, 'error': 'tipo de documento desconocido'}), 400

    # Validar que la firma sea realmente un PNG en data URL (no un blob arbitrario).
    firma_png = data.get('firma_png') or ''
    if not firma_png.startswith('data:image/png;base64,'):
        return jsonify({'ok': False, 'error': 'Firma inválida'}), 400

    datos_pac = consentimientos.datos_paciente(rut)
    if not datos_pac:
        return jsonify({'ok': False, 'error': 'Paciente no encontrado'}), 404

    # IP real del firmante: CF-Connecting-IP en Render (ver _ip_cliente; con
    # remote_addr quedaba registrada una IP de Cloudflare). NO se lee
    # X-Forwarded-For crudo (falsificable por el cliente). Localmente será 127.0.0.1.
    ip_origen = '' if _ip_cliente() == '?' else _ip_cliente()

    # Acotar los campos de texto libre que van al PDF (defensa extra sobre
    # MAX_CONTENT_LENGTH; evita PDFs desmesurados por un solo campo).
    def _cap(v, n=300):
        return (str(v or '')).strip()[:n]

    pdf_datos = {
        **datos_pac, 'tipo': tipo,
        'tratamiento':       _cap(data.get('tratamiento')),
        'dentista_actual':   _cap(data.get('dentista_actual')),
        'quien_firma':       'apoderado' if data.get('quien_firma') == 'apoderado' else 'paciente',
        'apoderado_nombre':  _cap(data.get('apoderado_nombre'), 120),
        'apoderado_rut':     _cap(data.get('apoderado_rut'), 20),
        'fecha':             _cap(data.get('fecha'), 40) or fechas.hoy_chile().isoformat(),
        'firma_png':         firma_png,
        'consent_id':        consent_id,
        'ip':                ip_origen,
    }
    try:
        ruta_pdf = consentimientos.generar_pdf(pdf_datos)
    except Exception as e:
        return jsonify({'ok': False, 'error': f'Error al generar el PDF: {e}'}), 500

    # Hash SHA-256 de los bytes reales del PDF → ancla de integridad verificable.
    pdf_sha = consentimientos.hash_pdf(ruta_pdf)
    consentimientos.marcar_firmado(consent_id, ruta_pdf, pdf_sha256=pdf_sha)
    if de_cola:
        consentimientos.limpiar_cola_tablet()

    # Respaldo en Drive — no debe tumbar la firma si falla (el PDF ya quedó
    # guardado localmente); solo se registra el resultado.
    import drive_backup
    resultado_drive = drive_backup.subir_pdf(ruta_pdf)
    consentimientos.marcar_respaldo_drive(consent_id, resultado_drive.get('ok'), resultado_drive.get('file_id'))
    if not resultado_drive.get('ok'):
        print(f"[consentimiento] Respaldo a Drive falló para {consent_id}: {resultado_drive.get('error')}")

    # Enviar copia firmada al email del paciente (si tenemos su correo real).
    # No debe tumbar la firma si el correo falla. IMPORTANTE: enviar_copia_consentimiento()
    # NUNCA lanza excepción — atrapa sus propios errores y devuelve {'ok': False, 'error': ...}.
    # Por eso hay que revisar el resultado explícitamente (antes se ignoraba y el envío
    # fallaba en silencio sin dejar rastro).
    try:
        import pacientes as _pac
        rec = _pac.lookup(rut) or {}
        email_pac = (rec.get('email') or '').strip()
        if '@' in email_pac:
            tipo_label = consentimientos.TIPOS_DOCUMENTO.get(tipo, 'Consentimiento informado')
            resultado_copia = notify.enviar_copia_consentimiento(rec, ruta_pdf, tipo_label)
            if not resultado_copia.get('ok'):
                print(f"[consentimiento] Copia por mail falló para {consent_id}: {resultado_copia.get('error')}")
        else:
            print(f"[consentimiento] Sin email registrado para {consent_id} — no se envía copia")
    except Exception as e:
        print(f"[consentimiento] Envío de copia al paciente falló para {consent_id}: {e}")

    return jsonify({'ok': True, 'id': consent_id})


@app.route('/api/consentimientos', methods=['GET'])
def consentimientos_listar():
    """Lista para la futura pestaña 'Consentimientos' del panel admin.
    Protegido por ADMIN_TOKEN."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    return jsonify({'ok': True, 'items': consentimientos.listar(request.args.get('estado'))})


@app.route('/api/consentimiento/marcar-subido', methods=['POST'])
def consentimiento_marcar_subido():
    """Marca un consentimiento como subido a la ficha de DentiDesk. Lo llama el
    proceso de subida nocturna tras confirmar que el PDF quedó en Informes.
    Body: {id}. Protegido por ADMIN_TOKEN."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    consent_id = (request.json or {}).get('id', '')
    if not consent_id or not consentimientos.obtener_registro(consent_id):
        return jsonify({'ok': False, 'error': 'Consentimiento no encontrado'}), 404
    consentimientos.marcar_subido_dentidesk(consent_id)
    return jsonify({'ok': True})


@app.route('/api/consentimiento/borrar', methods=['POST'])
def consentimiento_borrar():
    """Borra un consentimiento NO firmado (estado 'enviado') del registro.
    Un consentimiento firmado NUNCA se borra (es registro clínico/legal).
    Body: {id}. Protegido por ADMIN_TOKEN."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    consent_id = (request.json or {}).get('id', '')
    ok, error = consentimientos.borrar_registro(consent_id)
    if not ok:
        return jsonify({'ok': False, 'error': error}), 409 if 'firmado' in (error or '') else 404
    return jsonify({'ok': True})


@app.route('/api/consentimiento/reenviar-copia', methods=['POST'])
@rate_limit('20 per minute')
def consentimiento_reenviar_copia():
    """Reenvía la copia en PDF de un consentimiento YA firmado al email del
    paciente. Botón "Reenviar copia" del panel — cubre los casos que se
    firmaron antes de que existiera el envío automático, o donde falló.
    Body: {id}. Protegido por ADMIN_TOKEN."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403

    consent_id = (request.json or {}).get('id', '')
    item = consentimientos.obtener_registro(consent_id)
    if not item:
        return jsonify({'ok': False, 'error': 'Consentimiento no encontrado'}), 404
    if item.get('estado') not in ('firmado', 'subido'):
        return jsonify({'ok': False, 'error': 'Este consentimiento aún no está firmado'}), 409

    ruta_pdf = item.get('pdf_path')
    if not ruta_pdf or not os.path.exists(ruta_pdf):
        return jsonify({'ok': False, 'error': 'No se encontró el archivo PDF en el servidor'}), 404

    import pacientes as _pac
    rec = _pac.lookup(item.get('rut', '')) or {}
    email_pac = (rec.get('email') or '').strip()
    if '@' not in email_pac:
        return jsonify({'ok': False, 'error': 'El paciente no tiene email registrado'}), 400

    tipo_label = consentimientos.TIPOS_DOCUMENTO.get(item.get('tipo'), 'Consentimiento informado')
    resultado = notify.enviar_copia_consentimiento(rec, ruta_pdf, tipo_label)
    if not resultado.get('ok'):
        return jsonify({'ok': False, 'error': resultado.get('error') or 'No se pudo enviar el correo'}), 502
    return jsonify({'ok': True, 'email_enmascarado': _enmascarar_email(email_pac)})


@app.route('/api/consentimiento/alerta-pendientes', methods=['GET'])
def consentimiento_alerta_pendientes():
    """Panel/diagnostico: consentimientos sin firmar cuyo paciente tiene cita
    HOY (o el dia que se pase en ?fecha=YYYY-MM-DD, util para mirar el de
    mañana sin esperar al barrido de las 08:30). Solo lectura, no manda
    correo. Protegido por ADMIN_TOKEN."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    fecha = request.args.get('fecha') or fechas.hoy_chile()
    try:
        items = consentimientos.pendientes_con_cita_en(fecha)
    except ValueError:
        return jsonify({'ok': False, 'error': 'Fecha invalida, usa YYYY-MM-DD'}), 400
    return jsonify({'ok': True, 'items': items})


@app.route('/api/consentimiento/alerta-pendientes/run', methods=['POST'])
def consentimiento_alerta_pendientes_run():
    """Corre a mano el barrido + aviso a recepcion (para probar sin esperar
    a las 08:30) -- mismo criterio que /api/control-dental/run. Protegido
    por ADMIN_TOKEN."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    hoy, manana = _procesar_alerta_consentimientos()
    return jsonify({'ok': True, 'hoy': hoy, 'manana': manana,
                    'avisado': bool(hoy or manana)})


@app.route('/api/consentimiento/limpiar-huerfanos', methods=['POST'])
def consentimiento_limpiar_huerfanos():
    """One-off: aplica retroactivamente a TODO el historial el cierre de
    hermanos que hoy hace marcar_firmado() -- los consentimientos que quedaron
    en 'enviado' cuando el paciente ya habia firmado otro del mismo tipo.

    Pensado para correrse UNA vez tras desplegar este cambio, pero es
    idempotente y no hace red (solo reescribe estados en el JSON), asi que
    re-correrlo es inofensivo. Protegido por ADMIN_TOKEN."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    r = consentimientos.limpiar_huerfanos()
    print('[consentimiento] limpiar-huerfanos:', r)
    return jsonify({'ok': True, **r})


# ══════════════════════════════════════════════════════════════════════════════
# PSQ — Cuestionario de Sueño Pediátrico (screening, módulo psq.py)
# ══════════════════════════════════════════════════════════════════════════════
#
# El paciente/apoderado responde en /psq, sin sesión (público, como /consentimiento).
# El backend calcula el riesgo y le envía el resultado al doctor que atendió por
# última vez al paciente en DentiDesk (o a recepción si no se puede determinar).
# La resolución del doctor barre la agenda día por día hacia atrás (ver
# dentidesk.doctor_de_paciente) — puede tardar, así que corre en un hilo aparte
# para no bloquear la respuesta al paciente.

import psq


# ── Darse de baja de los avisos no asistenciales (bajas.py) ──────────────────
_BAJA_HTML = """<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">
<title>Darse de baja · Ortodoncia Richard</title>
<style>body{margin:0;background:#F0F5FB;font-family:Arial,Helvetica,sans-serif;color:#1A2535}
.c{max-width:460px;margin:8vh auto;background:#fff;border-radius:12px;padding:32px;box-shadow:0 2px 12px rgba(26,46,74,.1)}
h1{font-size:20px;color:#1A2E4A;margin:0 0 12px}p{font-size:15px;line-height:1.5;color:#4A5568}
button{width:100%;padding:14px;border:0;border-radius:8px;background:#1A2E4A;color:#fff;font-size:16px;font-weight:700;cursor:pointer}
small{color:#718096}</style></head><body><div class="c" id="c">
<h1>¿Dejar de recibir recordatorios?</h1>
<p>No le enviaremos más recordatorios de control, encuestas ni invitaciones de la clínica.</p>
<p><small>Las confirmaciones y recordatorios de una hora que usted ya agendó seguirán llegando: son parte de su atención.</small></p>
<button id="b">Sí, darme de baja</button></div>
<script>
document.getElementById('b').onclick = async function () {
  this.disabled = true;
  var t = new URLSearchParams(location.search).get('token') || '';
  var ok = false;
  try {
    var r = await fetch('/api/baja', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                      body: JSON.stringify({token: t})});
    ok = (await r.json()).ok;
  } catch (e) {}
  document.getElementById('c').innerHTML = ok
    ? '<h1>Listo</h1><p>Quedó registrada su baja. Si fue un error, escríbanos a recepcion@ortodonciarichard.cl.</p>'
    : '<h1>No pudimos registrar la baja</h1><p>El enlace no es válido. Escríbanos a recepcion@ortodonciarichard.cl y lo hacemos por usted.</p>';
};
</script></body></html>"""


@app.route('/baja')
def baja_page():
    # Abrir la pagina NO da de baja (los correos pre-abren los enlaces): hay boton.
    return _BAJA_HTML


@app.route('/api/baja', methods=['POST'])
@rate_limit('10 per minute')
def baja_confirmar():
    """Publica: la llave es el token firmado del enlace del correo."""
    import bajas
    rut = bajas.rut_de_token((request.json or {}).get('token'))
    if not rut:
        return jsonify({'ok': False, 'error': 'Enlace no válido'}), 400
    bajas.agregar(rut, 'correo')
    return jsonify({'ok': True})


@app.route('/api/bajas', methods=['GET', 'POST'])
def bajas_admin():
    """Panel: ver la lista general, agregar a alguien o deshacer una baja.
    POST {rut, quitar?, detalle?}."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import bajas
    if request.method == 'POST':
        data = request.json or {}
        rut = data.get('rut', '')
        if not scheduling.rut_valido(rut):
            return jsonify({'ok': False, 'error': 'RUT inválido'}), 400
        if data.get('quitar'):
            bajas.quitar(rut)
        else:
            bajas.agregar(rut, 'panel', data.get('detalle', ''))
    return jsonify({'ok': True, 'bajas': bajas.listar()})


@app.route('/psq')
def psq_page():
    return send_from_directory('.', 'psq.html')


def _procesar_psq(registro_id, rut, paciente_email_ctx):
    """Corre en un hilo aparte: resuelve el doctor tratante y envía el correo.
    No toca la respuesta ya devuelta al paciente."""
    try:
        cfg = scheduling.load_config()
        destinatario, doc_key, motivo = psq.resolver_destinatario(rut, cfg)
        doctor_label = psq.nombre_doctor(cfg, doc_key)
        resultado = paciente_email_ctx['resultado']
        r = notify.enviar_resultado_psq(destinatario, doctor_label, paciente_email_ctx,
                                        resultado, motivo)
        psq.actualizar_envio(registro_id, estado=('enviado' if r.get('ok') else 'error'),
                             destinatario=destinatario, doctor_key=doc_key,
                             motivo_envio=motivo, error=r.get('error', ''))
    except Exception as e:
        log.warning('psq: fallo al procesar el envio %s: %r', registro_id, e)
        psq.actualizar_envio(registro_id, estado='error', error=str(e))


@app.route('/api/psq/enviar', methods=['POST'])
@rate_limit('10 per minute')
def psq_enviar():
    """Recibe el cuestionario respondido desde psq.html. Body:
    {rut, nombre, apellido, respuestas: {p1..p22}}. Publica (el paciente la
    abre sin sesion) -- ver razon en test_seguridad.py."""
    data = request.json or {}
    rut = (data.get('rut') or '').strip()
    # Sin espacios de control (en particular \r\n): este texto va al Subject de un
    # email -- sin sanear, un nombre con salto de linea podria inyectar cabeceras
    # SMTP arbitrarias (header injection).
    nombre = re.sub(r'[\x00-\x1f\x7f]+', ' ', (data.get('nombre') or '')).strip()[:120]
    apellido = re.sub(r'[\x00-\x1f\x7f]+', ' ', (data.get('apellido') or '')).strip()[:120]
    respuestas = data.get('respuestas') or {}

    if not scheduling.rut_valido(rut):
        return jsonify({'ok': False, 'error': 'RUT inválido'}), 400
    if not nombre or not apellido:
        return jsonify({'ok': False, 'error': 'Falta el nombre o apellido del paciente'}), 400
    # Ley 21.719: son datos de salud de un menor. Sin la autorizacion expresa del
    # apoderado no se guarda nada (la casilla del navegador no basta: se exige aca).
    if data.get('consentimiento') is not True:
        return jsonify({'ok': False, 'codigo': 'sin_consentimiento',
                        'error': 'Falta la autorización del apoderado'}), 400
    consent_version = re.sub(r'[^\w.\-]', '', str(data.get('consentimiento_version') or ''))[:40]
    error_resp = psq.validar_respuestas(respuestas)
    if error_resp:
        return jsonify({'ok': False, 'error': error_resp}), 400

    resultado = psq.calcular_riesgo(respuestas)
    rut_limpio = scheduling.limpiar_rut(rut)
    ahora = fechas.ahora_chile()
    registro_id = f'{rut_limpio}-{ahora.strftime("%Y%m%dT%H%M%S")}'

    psq.guardar_envio(registro_id, {
        'id': registro_id, 'rut': rut_limpio, 'nombre': f'{nombre} {apellido}'.strip(),
        'fecha_iso': ahora.isoformat(), 'respuestas': respuestas,
        'puntaje': resultado['puntaje'], 'riesgo': resultado['riesgo'],
        'estado': 'pendiente',
        # Evidencia de la autorizacion: quien declaro ser, cuando y que texto acepto.
        'consentimiento': {'aceptado': True, 'rol': 'apoderado', 'version': consent_version,
                           'fecha_iso': ahora.isoformat()},
    })

    paciente_ctx = {
        'nombre': f'{nombre} {apellido}'.strip(),
        'rut_fmt': scheduling.formatear_rut(rut),
        'fecha_legible': ahora.strftime('%d-%m-%Y %H:%M'),
        'resultado': resultado,
    }
    import threading
    threading.Thread(target=_procesar_psq, args=(registro_id, rut, paciente_ctx),
                     daemon=True).start()

    return jsonify({'ok': True})


@app.route('/api/psq/historial', methods=['GET'])
def psq_historial():
    """Lista de envios recientes para el panel (nombre/rut/puntaje/riesgo/
    a quien se envio) -- protegido por ADMIN_TOKEN."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    return jsonify({'ok': True, 'items': psq.listar_envios()})


# ══════════════════════════════════════════════════════════════════════════════
# INFORME DE PRIMERA CONSULTA  (módulo informe_pc.py)
# ══════════════════════════════════════════════════════════════════════════════
#
# El Dr. abre /informe-pc desde el F2 con la cita de Primera Consulta abierta
# (query params con los datos del paciente), marca casillas y guarda. En
# recepción, /informe-pc?modo=recepcion lista lo del día y se imprime desde el
# navegador — no se usa print_agent.py, que está amarrado a la etiquetadora.
#
# Todas las rutas van con ADMIN_TOKEN salvo GET /informe-pc, que sirve la página
# y pide la clave al cargar (mismo criterio que /seguro).

import informe_pc
import transversal
import stopbang       # el instrumento de adultos: umbrales y talla de camisa
import tamizaje_link   # el cuestionario que el paciente contesta en su telefono


def _firma_data_uri(doc_key):
    """La firma del doctor como data URI, para que el documento impreso sea
    autocontenido y no dependa de una ruta de imagen servida aparte."""
    try:
        ruta = seguros.firma_de_doctor(doc_key)
        if not ruta:
            return ''
        import base64, mimetypes
        mime = mimetypes.guess_type(str(ruta))[0] or 'image/png'
        with open(ruta, 'rb') as fh:
            return 'data:%s;base64,%s' % (mime, base64.b64encode(fh.read()).decode())
    except Exception as e:
        app.logger.warning('informe-pc: no se pudo cargar la firma de %s: %s', doc_key, e)
        return ''


def _doctor_informe(doctor_texto=''):
    """Resuelve el doctor a partir del texto que trae el modal de DentiDesk.

    La firma y el timbre salen de donde el doctor YA los cargó: la pestaña
    Seguros del panel (`seguros.firma_de_doctor`). No hay una segunda carga ni
    un segundo lugar donde mantenerlos; si se agrega ahí, aparecen acá solos.

    Lo que el doctor escribió en Seguros MANDA sobre el config: el
    'nombre_visible' y la 'especialidad' de ese registro son los que él eligió
    para que salgan impresos junto a su firma.

    Si no se puede resolver el doctor, se devuelve lo que haya sin inventar un
    nombre: es mejor una firma en blanco que atribuirle el informe a otro
    profesional.
    """
    cfg = scheduling.load_config()
    key = ''
    try:
        key = dentidesk.doc_key_por_nombre(cfg, doctor_texto)
    except Exception:
        key = ''
    d = (cfg.get('doctores') or {}).get(key) or {}
    try:
        firmado = seguros.datos_doctor(key) if key else {}
    except Exception as e:
        app.logger.warning('informe-pc: no se pudieron leer los datos de firma de %s: %s', key, e)
        firmado = {}

    nombre = (firmado.get('nombre_visible') or d.get('professional_name')
              or (doctor_texto or '').strip())
    firma = _firma_data_uri(key) if key else ''
    return {
        'key': key,
        'nombre': ('Dr. ' + nombre) if nombre and not nombre.lower().startswith('dr') else nombre,
        'especialidad': firmado.get('especialidad') or d.get('titulo_impreso') or '',
        'registro': d.get('registro_prestador') or '',
        'firma_url': firma,
        # Para que recepción vea que ese informe saldría sin firma ANTES de
        # imprimirlo, en vez de descubrirlo con el papel en la mano.
        'sin_firma': not firma,
    }


def _clinica_informe():
    c = (scheduling.load_config().get('clinica') or {})
    return {'nombre': c.get('nombre', ''), 'direccion': c.get('direccion', ''),
            'telefono': c.get('telefono', ''), 'logo': '/informe-pc/logo.png'}


@app.route('/informe-pc')
def informe_pc_page():
    return send_from_directory('.', 'informe_pc.html')


@app.route('/informe-pc/logo.png')
def informe_pc_logo():
    """El logo de la cabecera de las hojas impresas.

    Va como ARCHIVO y no como fondo CSS a proposito: Chrome no imprime los
    background-image salvo que el usuario active "graficos de fondo" en el
    dialogo, y el logo no puede depender de que alguien se acuerde de marcar
    una casilla. Tampoco va como data URI para no repetir 40 KB en cada una de
    las cuatro hojas. Es publico: es el mismo logo del sitio."""
    return send_from_directory('.', 'logo_informe.png')


def _fecha_iso(valor):
    """Un YYYY-MM-DD de la query como date, o None si no se puede leer.

    None significa "usa el default", nunca una fecha inventada: quien lo recibe
    (pacientes.edad_a_fecha) ya sabe caer a hoy.
    """
    from datetime import date as _date
    try:
        return _date.fromisoformat((valor or '').strip()[:10])
    except ValueError:
        return None


@app.route('/api/informe-pc/catalogo', methods=['GET'])
def informe_pc_catalogo():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    # `hoy` lo manda el servidor y no lo pone el navegador: es la fecha por
    # defecto de un dato clinico, y el reloj de un PC puede estar corrido.
    return jsonify({'ok': True, 'catalogo': informe_pc.catalogo(),
                    'hoy': fechas.hoy_chile().isoformat()})


@app.route('/api/informe-pc/precarga', methods=['GET'])
@rate_limit('60 per minute')
def informe_pc_precarga():
    """Datos del paciente para prellenar el formulario del box: nombre, RUT,
    edad y sexo (que son los que necesita el percentil) y el PSQ que el
    apoderado ya haya respondido."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    rut = request.args.get('rut', '')
    import pacientes as _pac
    rec = _pac.lookup(rut) or {}
    fnac = rec.get('fecha_nacimiento') or ''
    # ⚠️ La edad va referida a la FECHA DEL INFORME, no a hoy. Un informe
    # fechado hacia atras se compara contra la fila de Bishara de la edad que el
    # paciente tenia ese dia; con la de hoy el percentil sale plausible y
    # equivocado, que es justo el error que nadie nota mirando el papel.
    # Sin `fecha` (el caso normal, informe de hoy) se comporta como siempre.
    edad = _pac.edad_a_fecha(fnac, _fecha_iso(request.args.get('fecha'))) if fnac else -1
    nombre = ' '.join(x for x in [rec.get('nombres'), rec.get('apellidos')] if x).strip()

    # El sexo declarado tiene UNA fuente (el export del panel), asi que al
    # paciente nuevo le falta. Si no esta, se SUGIERE por el nombre --con la
    # evidencia de esta misma base-- y se manda aparte, marcado como sugerencia:
    # el formulario lo prellena pero el doctor lo ve y lo corrige en un clic.
    sexo = rec.get('genero') or ''
    sugerido = _pac.sugerir_genero(rec.get('nombres') or nombre) if not sexo else None

    return jsonify({
        'ok': True,
        'nombre': nombre,
        'rut_fmt': scheduling.formatear_rut(rut) if rut else '',
        'fecha_nacimiento': fnac,
        'edad': (edad if edad >= 0 else None),
        'sexo': sexo,
        'sexo_sugerido': (sugerido or {}).get('sexo', ''),
        'sexo_sugerido_detalle': sugerido,
        'psq': psq.ultimo_por_rut(rut),
    })


@app.route('/api/informe-pc/percentil', methods=['GET'])
def informe_pc_percentil():
    """Lectura en vivo mientras se escriben las mediciones. Devuelve el mismo
    contrato de transversal.percentil (con 'ok' False cuando no hay
    referencia para esa edad, que NO es lo mismo que estar en el promedio)."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    a = request.args
    r = transversal.percentil(a.get('medida', ''), a.get('arcada', ''),
                              (a.get('sexo') or '').upper()[:1], a.get('edad'),
                              a.get('mm'), a.get('tramo') or None)
    if r.get('ok'):
        r['lectura'] = transversal.etiqueta_percentil(r['percentil'])
    return jsonify(r)


@app.route('/api/informe-pc/tamizaje', methods=['POST'])
def informe_pc_tamizaje():
    """Puntúa el tamizaje en vivo mientras el Dr. llena el formulario, sin
    guardar nada. Así el puntaje del FAIREST y el del STOP-BANG salen del mismo
    código que imprime el papel, en vez de una copia de los umbrales en el JS."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    d = request.get_json(silent=True) or {}
    return jsonify({'ok': True, 'tamizaje': informe_pc.puntuar_tamizaje(d)})


@app.route('/api/informe-pc/guardar', methods=['POST'])
def informe_pc_guardar():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    d = request.get_json(silent=True) or {}
    if not (d.get('nombre') or '').strip():
        return jsonify({'ok': False, 'error': 'Falta el nombre del paciente'}), 400
    if not (d.get('rut') or '').strip():
        return jsonify({'ok': False, 'error': 'Falta el RUT del paciente'}), 400
    # Sin impresion diagnostica queda como BORRADOR, no se rechaza: es lo que se
    # guarda al mostrarle al paciente el QR del cuestionario o al colgar una
    # imagen, apenas empieza la consulta y antes de que haya nada que concluir.
    # Recepcion no lo ve hasta que este completo (informe_pc.listar filtra por
    # 'conclusion'), asi que un borrador no puede terminar impreso.
    d['rut'] = scheduling.limpiar_rut(d.get('rut'))
    d['rut_fmt'] = scheduling.formatear_rut(d.get('rut_fmt') or d['rut'])
    d.setdefault('fecha', fechas.hoy_chile().isoformat())
    iid = informe_pc.guardar(d)
    return jsonify({'ok': True, 'id': iid})


def _proyectar_informes(items):
    """La fila de un informe en una lista: lo justo para decidir si abrirlo.

    Devuelve lo mismo para recepcion, para el buscador y para el bloque de
    informes previos -- una sola proyeccion, para que las tres pantallas no
    muestren campos distintos del mismo informe.

    ⚠️ 'sin_firma' se memoiza POR LLAMADA y no entre requests. Resolverlo cuesta
    leer el config, resolver el doctor y base64-ear su firma desde el disco, y
    antes se pagaba UNA VEZ POR FILA: con los diez informes de un dia pasaba,
    con el historial completo de un paciente no. Memoizarlo entre requests seria
    peor de otra forma: un doctor que acaba de subir su firma tiene que verlo al
    instante, no cuando expire un cache.
    """
    cache = {}

    def sin_firma(txt):
        if txt not in cache:
            cache[txt] = _doctor_informe(txt).get('sin_firma', True)
        return cache[txt]

    out = []
    for i in items:
        conc = informe_pc.CONCLUSIONES_MAP.get(i.get('conclusion') or '')
        out.append({
            'id': i.get('id'), 'nombre': i.get('nombre'), 'rut_fmt': i.get('rut_fmt'),
            'fecha': i.get('fecha'), 'edad': i.get('edad'),
            'creado': i.get('creado'), 'impreso': i.get('impreso'),
            'editado_tras_imprimir': i.get('editado_tras_imprimir'),
            'doctor_texto': i.get('doctor_texto') or '',
            'conclusion_label': (conc or {}).get('etiqueta', ''),
            'ordenes_labels': [informe_pc.ORDENES[c]['etiqueta']
                               for c in (i.get('ordenes') or []) if c in informe_pc.ORDENES],
            'sin_firma': sin_firma(i.get('doctor_texto') or ''),
        })
    return out


@app.route('/api/informe-pc/pendientes', methods=['GET'])
def informe_pc_pendientes():
    """Lo que ve recepción: los informes del día, con las órdenes ya resueltas
    a texto para saber qué presupuestar sin abrir cada uno."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    fecha = request.args.get('fecha') or fechas.hoy_chile().isoformat()
    solo = request.args.get('solo_pendientes') == '1'
    items = _proyectar_informes(informe_pc.listar(fecha=fecha, solo_pendientes=solo))
    return jsonify({'ok': True, 'fecha': fecha, 'informes': items})


@app.route('/api/informe-pc/buscar', methods=['GET'])
def informe_pc_buscar():
    """Busca en TODOS los informes, no solo en los de hoy.

    Hasta ahora un informe era inalcanzable al dia siguiente: recepcion pedia
    los del dia y no habia otra puerta. Esto es esa puerta, y la usan las tres
    pantallas (recepcion, el buscador y la pestania del panel).
    """
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    limite = arg_int('limite', 50, minimo=1, maximo=200)
    offset = arg_int('offset', 0, minimo=0)
    encontrados = informe_pc.buscar(
        desde=(request.args.get('desde') or '').strip() or None,
        hasta=(request.args.get('hasta') or '').strip() or None,
        ftexto=(request.args.get('texto') or '').strip(),
        doctor=(request.args.get('doctor') or '').strip(),
        solo_pendientes=request.args.get('solo_pendientes') == '1')
    # El total se cuenta ANTES de cortar: es lo que le dice al panel si ofrece
    # "ver mas" o si ya mostro todo.
    return jsonify({'ok': True, 'total': len(encontrados),
                    'informes': _proyectar_informes(encontrados[offset:offset + limite])})


@app.route('/api/informe-pc/progreso', methods=['GET'])
def informe_pc_progreso():
    """Como cambiaron las mediciones del paciente entre sus informes.

    Con menos de dos informes con mediciones devuelve columnas vacias: no hay
    evolucion que mostrar con un solo punto, y una tabla de una columna invita a
    leer como progreso lo que es una foto.
    """
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    return jsonify({'ok': True, 'progreso': informe_pc.progreso(
        (request.args.get('rut') or '').strip(),
        excluir_id=(request.args.get('excluir') or '').strip() or None)})


@app.route('/api/informe-pc/previos', methods=['GET'])
def informe_pc_previos():
    """Los otros informes de este paciente.

    Va en endpoint propio y NO dentro de /precarga aunque esa ya reciba el rut:
    reabrir un informe para editarlo no pasa por /precarga, y el bloque tambien
    tiene que refrescarse cuando el Dr. corrige el RUT a mano en el formulario.

    Un paciente sin informes previos devuelve 200 con lista vacia, nunca 404:
    "es su primera vez" es una respuesta valida, no un error.
    """
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    items = informe_pc.previos((request.args.get('rut') or '').strip(),
                               excluir_id=(request.args.get('excluir') or '').strip() or None,
                               limite=arg_int('limite', 20, minimo=1, maximo=100))
    return jsonify({'ok': True, 'informes': _proyectar_informes(items)})


@app.route('/api/informe-pc/link-estudio', methods=['POST'])
def informe_pc_link_estudio():
    """Crea el link corto para que el paciente agende las DOS citas del Estudio
    Integral, con su RUT, su doctor y el motivo ya elegidos.

    Se guarda dentro del informe: reimprimir el mismo documento no puede generar
    un link distinto, porque el paciente ya se llevo el papel con el anterior.
    """
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    d = request.get_json(silent=True) or {}
    item = informe_pc.obtener(d.get('id', ''))
    if not item:
        return jsonify({'ok': False, 'error': 'Guarda el informe antes de generar el link'}), 404

    ya = item.get('agendar_estudio_link')
    if ya and ya.get('url'):
        return jsonify({'ok': True, 'link': ya, 'reusado': True})

    doc = _doctor_informe(item.get('doctor_texto') or '')
    if not doc.get('key'):
        return jsonify({'ok': False,
                        'error': 'No se pudo determinar el doctor de la cita'}), 409
    try:
        creado = link_agenda.crear(item.get('rut'), doc['key'], informe_pc.MOTIVO_ESTUDIO,
                                   id_agenda_origen=item.get('id_agenda') or '')
    except Exception as e:
        app.logger.warning('informe-pc: no se pudo crear el link de estudio: %s', e)
        return jsonify({'ok': False, 'error': 'No se pudo crear el link'}), 502

    link = {'url': creado.get('url', ''), 'expira': creado.get('expira', ''),
            'qr': informe_pc.qr_data_uri(creado.get('url', '')),
            'texto': informe_pc.TEXTO_LINK_ESTUDIO}
    informe_pc.guardar({'id': item['id'], 'rut': item.get('rut'),
                        'nombre': item.get('nombre'), 'conclusion': item.get('conclusion'),
                        'agendar_estudio_link': link})
    return jsonify({'ok': True, 'link': link})


@app.route('/api/informe-pc/documento', methods=['GET'])
def informe_pc_documento():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    iid = request.args.get('id', '')
    item = informe_pc.obtener(iid)
    if not item:
        return jsonify({'ok': False, 'error': 'No se encontro ese informe'}), 404
    doc = _doctor_informe(item.get('doctor_texto') or '')
    return jsonify({'ok': True,
                    'documento': informe_pc.armar_documento(item, doctor=doc,
                                                            clinica=_clinica_informe())})


@app.route('/api/informe-pc/obtener', methods=['GET'])
def informe_pc_obtener():
    """El informe TAL COMO SE GUARDO, para volver a abrirlo en el formulario.

    Distinto de /documento, que lo devuelve ya armado para imprimir: ahi los
    hallazgos vienen con su texto y las mediciones con su percentil, y con eso
    no se puede repoblar un formulario de casillas."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    item = informe_pc.obtener(request.args.get('id', ''))
    if not item:
        return jsonify({'ok': False, 'error': 'No se encontro ese informe'}), 404
    return jsonify({'ok': True, 'informe': item})


@app.route('/api/informe-pc/imagen', methods=['POST'])
def informe_pc_imagen():
    """Anexa una imagen al informe. El navegador la manda ya reducida y con su
    miniatura: en Render no hay Pillow y el request tiene que caber en los 3 MB
    del MAX_CONTENT_LENGTH."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    d = request.get_json(silent=True) or {}
    r = informe_pc.agregar_imagen(d.get('id', ''), d.get('data'), d.get('thumb'),
                                  d.get('titulo', ''))
    return jsonify(r), (200 if r.get('ok') else 400)


@app.route('/api/informe-pc/imagen/borrar', methods=['POST'])
def informe_pc_imagen_borrar():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    d = request.get_json(silent=True) or {}
    ok = informe_pc.borrar_imagen(d.get('id', ''), d.get('archivo', ''))
    return jsonify({'ok': ok}), (200 if ok else 404)


@app.route('/api/informe-pc/imagenes', methods=['GET'])
def informe_pc_imagenes():
    """Las miniaturas, para repoblar el formulario al reabrir un informe."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    return jsonify({'ok': True,
                    'imagenes': informe_pc.imagenes_de(request.args.get('id', ''), thumbs=True)})


@app.route('/api/informe-pc/tamizaje-link', methods=['POST'])
def informe_pc_tamizaje_link():
    """Crea el link + QR para que el paciente contesta el cuestionario de sueno
    desde su telefono, ahi mismo en la consulta."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    d = request.get_json(silent=True) or {}
    item = informe_pc.obtener(d.get('id', ''))
    if not item:
        return jsonify({'ok': False, 'error': 'Guarda el informe antes de generar el QR'}), 404
    edad = informe_pc._edad_de(item)
    if edad is None:
        return jsonify({'ok': False,
                        'error': 'Falta la edad: sin ella no se sabe que cuestionario toca'}), 409

    token = tamizaje_link.crear_token(item['id'], item.get('rut', ''),
                                      item.get('nombre', ''), edad, item.get('sexo', ''))
    url = request.url_root.rstrip('/') + '/tamizaje?token=' + token
    return jsonify({'ok': True, 'url': url, 'qr': informe_pc.qr_data_uri(url),
                    'tipo': tamizaje_link.tipo_para(edad),
                    'vigencia_min': tamizaje_link.VIGENCIA_SEGUNDOS // 60})


@app.route('/tamizaje')
def tamizaje_page():
    """Pagina publica del cuestionario. El token va en la URL porque lo abre el
    paciente desde su telefono escaneando un QR: no hay sesion ni clave."""
    return send_from_directory('.', 'tamizaje.html')


@app.route('/api/tamizaje/datos', methods=['GET'])
@rate_limit('30 per minute')
def tamizaje_datos():
    """Las preguntas que le tocan a ese paciente. Publico: la llave es el token
    firmado, que ademas vence."""
    datos = tamizaje_link.leer_token(request.args.get('token', ''))
    if not datos.get('ok'):
        return jsonify({'ok': False, 'motivo': datos.get('motivo')}), 400
    return jsonify({'ok': True, 'nombre': datos.get('nombre', ''),
                    'formulario': tamizaje_link.formulario(datos.get('edad'))})


@app.route('/api/tamizaje/enviar', methods=['POST'])
@rate_limit('10 per minute')
def tamizaje_enviar():
    """Recibe el cuestionario contestado y lo deja EN el informe.

    El resultado se congela dentro del informe a proposito: si el paciente
    contesta otro PSQ el mes que viene, el papel que ya se imprimio no puede
    cambiar de contenido retroactivamente.
    """
    d = request.get_json(silent=True) or {}
    datos = tamizaje_link.leer_token(d.get('token', ''))
    if not datos.get('ok'):
        return jsonify({'ok': False, 'motivo': datos.get('motivo')}), 400

    item = informe_pc.obtener(datos.get('id', ''))
    if not item:
        return jsonify({'ok': False, 'error': 'El informe ya no existe'}), 404

    respuestas = d.get('respuestas') or {}
    tam = dict(item.get('tamizaje') or {})

    if tamizaje_link.tipo_para(datos.get('edad')) == 'stopbang':
        sb = dict(tam.get('stopbang') or {})
        for k in ('ronquido', 'cansancio', 'apneas', 'presion'):
            if respuestas.get(k) in ('si', 'no'):
                sb[k] = respuestas[k]
        for k in ('peso', 'talla'):
            if respuestas.get(k):
                sb[k] = respuestas[k]

        # El cuello se le pregunta como talla de camisa, que es el dato que la
        # persona sabe. Una medicion con huincha hecha en la clinica SIEMPRE le
        # gana: es la del instrumento publicado, y la de camisa es referida.
        cm = stopbang.cuello_desde_camisa(respuestas.get('cuello_camisa'))
        if cm is not None and sb.get('cuello_origen', 'camisa') == 'camisa':
            sb['cuello'] = cm
            sb['cuello_camisa'] = respuestas.get('cuello_camisa')
            sb['cuello_origen'] = 'camisa'

        sb['edad'] = datos.get('edad')
        # El sexo NO se le pregunta al paciente: ya viene en su ficha.
        sb['sexo'] = datos.get('sexo') or item.get('sexo') or ''
        sb['respondido_por_el_paciente'] = fechas.ahora_chile().isoformat(timespec='seconds')
        tam['stopbang'] = sb
    else:
        error = psq.validar_respuestas(respuestas)
        if error:
            return jsonify({'ok': False, 'error': 'Faltan respuestas'}), 400
        r = psq.calcular_riesgo(respuestas)
        ahora = fechas.ahora_chile()
        # Se guarda tambien en el registro del PSQ para que aparezca en su
        # historial y lo encuentre psq.ultimo_por_rut(), igual que si lo hubiera
        # contestado por /psq.
        rut_limpio = scheduling.limpiar_rut(datos.get('rut', ''))
        psq.guardar_envio('%s-%s' % (rut_limpio, ahora.strftime('%Y%m%dT%H%M%S')), {
            'id': '%s-%s' % (rut_limpio, ahora.strftime('%Y%m%dT%H%M%S')),
            'rut': rut_limpio, 'nombre': datos.get('nombre', ''),
            'fecha_iso': ahora.isoformat(), 'respuestas': respuestas,
            'puntaje': r['puntaje'], 'riesgo': r['riesgo'], 'estado': 'desde_informe',
        })
        tam['psq'] = {'puntaje': r['puntaje'], 'riesgo': r['riesgo'],
                      'riesgo_alto': r['riesgo'] == 'alto', 'corte': r['corte'],
                      'fecha': ahora.date().isoformat()}

    informe_pc.guardar({'id': item['id'], 'rut': item.get('rut'),
                        'nombre': item.get('nombre'), 'conclusion': item.get('conclusion'),
                        'tamizaje': tam})
    return jsonify({'ok': True})


@app.route('/api/tamizaje/historial', methods=['GET'])
def tamizaje_historial():
    """Los tamizajes de sueno contestados, PSQ y STOP-BANG juntos.

    Lo consume la pestania "Sueno" del panel. Devuelve nombre y RUT porque el
    punto es saber A QUIEN hay que llamar; va con ADMIN_TOKEN, como el resto.
    NO devuelve el detalle respuesta por respuesta: para eso esta el informe.
    """
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    try:
        limite = max(1, min(int(request.args.get('limite', 300)), 1000))
    except (TypeError, ValueError):
        limite = 300
    return jsonify({'ok': True, 'items': tamizaje_link.historial(limite=limite)})


@app.route('/api/informe-pc/marcar-impreso', methods=['POST'])
def informe_pc_marcar_impreso():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    d = request.get_json(silent=True) or {}
    ok = informe_pc.marcar_impreso(d.get('id', ''), d.get('quien', ''))
    return jsonify({'ok': ok}), (200 if ok else 404)


# ══════════════════════════════════════════════════════════════════════════════
# SEGUROS COMPLEMENTARIOS  (formularios de reembolso — módulo seguros.py)
# ══════════════════════════════════════════════════════════════════════════════
#
# La secretaria abre /seguro desde el asistente F2 (query params con los datos
# de la cita). La página llama a /api/seguro/* con X-Admin-Token (mismo token
# del panel, guardado en localStorage). El PDF de vista previa se sirve por URL
# con token firmado propio (un <iframe> no puede mandar headers).

import seguros
import link_aseguradora


def _link_cambio_aseguradora(rut):
    """URL con token para que el paciente actualice su aseguradora (va al pie del
    correo del formulario). Best-effort: si falla, el correo sale igual sin el pie."""
    try:
        return link_aseguradora.crear(rut, request.url_root.rstrip('/'))['url']
    except Exception as e:
        app.logger.warning('seguro: no se pudo crear link de aseguradora: %s', e)
        return ''


@app.route('/seguro')
def seguro_page():
    return send_from_directory('.', 'seguros_secretaria.html')


@app.route('/actualizar-seguro')
def actualizar_seguro_page():
    """Página pública donde el paciente actualiza su aseguradora (token en la URL)."""
    return send_from_directory('.', 'actualizar_seguro.html')


@app.route('/api/seguro/init', methods=['GET'])
def seguro_init():
    """Catálogos para poblar la página: aseguradoras activas + doctores."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    cfg = scheduling.load_config()
    doctores = [{'key': k, 'nombre': f"Dr. {v.get('professional_name', k.title())}"}
                for k, v in (cfg.get('doctores') or {}).items()
                if isinstance(v, dict)]
    # 'capacidad' = cuantas lineas de prestacion entran en SU formulario oficial
    # (0 = sin limite, ej. EUROAMERICA que usa el informe propio). La pagina avisa
    # antes de enviar si el paciente trae mas: las que sobran se resumen en la
    # ultima fila y el detalle completo se adjunta en una hoja anexa.
    aseguradoras = [{'key': a['key'], 'nombre': a.get('nombre', a['key']),
                     'tiene_plantilla': bool(a.get('plantilla_pdf')),
                     'capacidad': seguros.capacidad_formulario(a['key'])}
                    for a in seguros.listar_aseguradoras()]
    return jsonify({'ok': True, 'aseguradoras': aseguradoras, 'doctores': doctores})


@app.route('/api/seguro/precarga', methods=['GET'])
@rate_limit('60 per minute')
def seguro_precarga():
    """Prellenado de la página: datos del paciente (base local), preferencia de
    aseguradora + datos extra guardados, y prestaciones sugeridas por motivo."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    rut = request.args.get('rut', '')
    motivo = request.args.get('motivo', '')
    import pacientes as _pac
    rec = _pac.lookup(rut)
    pref = seguros.paciente_seguro(rut) or {}
    cfg = scheduling.load_config()
    aseg = seguros.obtener_aseguradora(pref.get('ultima_aseguradora')) if pref.get('ultima_aseguradora') else None
    # datos_extra es lo que la secretaria escribio A MANO en el modulo de seguros
    # (siempre manda, puede haberlo corregido a proposito). La base local solo
    # rellena los huecos: direccion (sembrada del Excel de pacientes) y fecha de
    # nacimiento (del export de cumpleanos). Misma funcion que usa armar_valores,
    # para que la pagina muestre exactamente lo que va a salir en el PDF.
    datos_extra = seguros.completar_datos_extra(rut, pref.get('datos_extra'))
    return jsonify({
        'ok': True,
        'paciente': rec or None,
        'datos_extra': datos_extra,
        'ultima_aseguradora': pref.get('ultima_aseguradora'),
        'ultima_aseguradora_nombre': (aseg or {}).get('nombre'),
        'primera_vez': not bool(pref.get('ultima_aseguradora')),
    })


@app.route('/api/seguro/prestaciones', methods=['GET'])
def seguro_prestaciones():
    """Catálogo interno con la traducción de la aseguradora elegida (items:
    [{codigo, descripcion}] — vacío si aún no hay mapeo para esa aseguradora)."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    aseg = request.args.get('aseguradora', '')
    return jsonify({'ok': True,
                    'prestaciones': seguros.prestaciones_para_aseguradora(aseg)})


@app.route('/api/seguro/paciente', methods=['POST'])
def seguro_paciente_guardar():
    """Upsert de la preferencia del paciente (última aseguradora usada) y sus
    datos extra (fecha de nacimiento, dirección) para precargar la próxima vez."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.json or {}
    rut = (data.get('rut') or '').strip()
    if not rut:
        return jsonify({'ok': False, 'error': 'Falta el RUT'}), 400
    seguros.guardar_paciente_seguro(rut, aseguradora=data.get('aseguradora'),
                                    datos_extra=data.get('datos_extra'))
    return jsonify({'ok': True})


@app.route('/api/seguro/previsualizar', methods=['POST'])
@rate_limit('30 per minute')
def seguro_previsualizar():
    """Genera el PDF rellenado (plantilla oficial si está mapeada; si no, el
    PDF genérico propio) y lo registra en estado 'generado'. Devuelve form_id
    + URL del PDF con token firmado para el iframe de vista previa."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.json or {}
    rut = (data.get('rut') or '').strip()
    aseg_key = (data.get('aseguradora') or '').strip()
    filas = data.get('prestaciones') or []
    if not rut:
        return jsonify({'ok': False, 'error': 'Falta el RUT del paciente'}), 400
    if not aseg_key:
        return jsonify({'ok': False, 'error': 'Elige una aseguradora'}), 400
    if not filas:
        return jsonify({'ok': False, 'error': 'Agrega al menos una prestación'}), 400

    doctor_key = (data.get('doctor') or '').strip()
    cfg = scheduling.load_config()
    doc_cfg = (cfg.get('doctores') or {}).get(doctor_key)
    doctor_nombre = (f"Dr. {doc_cfg['professional_name']}"
                     if isinstance(doc_cfg, dict) and doc_cfg.get('professional_name')
                     else doctor_key)

    valores = seguros.armar_valores({
        'rut': rut,
        'nombre': data.get('nombre', ''),
        'apellido': data.get('apellido', ''),
        'email': data.get('email', ''),
        'telefono': data.get('telefono', ''),
        'datos_extra': data.get('datos_extra') or {},
        'doctor_nombre': doctor_nombre,
        # Fecha de la atención/boleta: el formulario se fecha con ella (no "hoy").
        'fecha_atencion': data.get('fecha_atencion', ''),
    }, filas)
    # RUT y especialidad del profesional (los piden varios formularios) viven
    # en el indice de firmas de seguros; especialidad cae al scheduling_config.
    doc_datos = seguros.datos_doctor(doctor_key)
    valores['doctor_rut'] = doc_datos.get('rut', '')
    especialidad = doc_datos.get('especialidad', '')
    if not especialidad and isinstance(doc_cfg, dict):
        especialidad = (doc_cfg.get('especialidad') or '').title()
    valores['doctor_especialidad'] = especialidad
    if doc_datos.get('nombre_visible'):
        valores['doctor_nombre'] = doc_datos['nombre_visible']
        valores['doctor_nombres'], valores['doctor_apellidos'] = \
            seguros.partir_nombre_doctor(doc_datos['nombre_visible'])

    try:
        pdf_path = seguros.rellenar_pdf(aseg_key, valores, firma_doctor_key=doctor_key)
    except Exception as e:
        app.logger.error('seguro: error generando PDF: %s', e)
        return jsonify({'ok': False, 'error': f'No se pudo generar el PDF: {e}'}), 500

    # Reutiliza el borrador si ya hay uno sin enviar de este mismo formulario:
    # ajustar valores y volver a previsualizar no debe dejar una fila (y un PDF)
    # por cada clic. Ver seguros.crear_o_actualizar_borrador.
    form_id, _reutilizado = seguros.crear_o_actualizar_borrador({
        'rut': rut, 'aseguradora': aseg_key, 'doctor': doctor_key,
        'prestaciones': filas, 'fecha_atencion': data.get('fecha_atencion', ''),
        'id_agenda': str(data.get('id_agenda', '')), 'pdf_path': pdf_path,
        'email': (data.get('email') or '').strip(),
    })
    token = seguros.generar_token_pdf(form_id)
    return jsonify({'ok': True, 'form_id': form_id,
                    'pdf_url': f'/api/seguro/pdf?token={token}'})


@app.route('/api/seguro/pdf', methods=['GET'])
@rate_limit('60 per minute')
def seguro_pdf():
    """Sirve el PDF generado para el iframe de vista previa. Auth por token
    firmado en la URL (corta duración) porque un iframe no manda headers."""
    from flask import send_file
    info = seguros.validar_token_pdf(request.args.get('token', ''))
    if not info:
        return jsonify({'ok': False, 'error': 'Link inválido o vencido'}), 403
    item = seguros.obtener_registro(info.get('form_id', ''))
    if not item or not item.get('pdf_path') or not os.path.exists(item['pdf_path']):
        return jsonify({'ok': False, 'error': 'PDF no encontrado'}), 404
    return send_file(item['pdf_path'], mimetype='application/pdf',
                     as_attachment=False, download_name='formulario-seguro.pdf')


@app.route('/api/seguro/enviar', methods=['POST'])
@rate_limit('30 per minute')
def seguro_enviar():
    """Envía el PDF generado al email del paciente (adjunto, Cc recepción) y
    marca el registro como 'enviado'. Body: {form_id, email?} — email opcional
    para corregir el destino sin regenerar el PDF."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.json or {}
    form_id = (data.get('form_id') or '').strip()
    item = seguros.obtener_registro(form_id)
    if not item:
        return jsonify({'ok': False, 'error': 'Formulario no encontrado (genera la vista previa de nuevo)'}), 404
    if not item.get('pdf_path') or not os.path.exists(item['pdf_path']):
        return jsonify({'ok': False, 'error': 'El PDF ya no está en el servidor (genera la vista previa de nuevo)'}), 404

    import pacientes as _pac
    email_dest = (data.get('email') or item.get('email') or '').strip()
    rec = _pac.lookup(item.get('rut', '')) or {}
    if '@' not in email_dest:
        email_dest = (rec.get('email') or '').strip()
    if '@' not in email_dest:
        return jsonify({'ok': False, 'error': 'El paciente no tiene email registrado'}), 400

    aseg = seguros.obtener_aseguradora(item.get('aseguradora', '')) or {}
    paciente = {'nombres': rec.get('nombres', ''), 'apellidos': rec.get('apellidos', ''),
                'email': email_dest}
    resultado = notify.enviar_formulario_seguro(
        paciente, item['pdf_path'], aseg.get('nombre', item.get('aseguradora', '')),
        link_cambio=_link_cambio_aseguradora(item.get('rut', '')))
    if not resultado.get('ok'):
        return jsonify({'ok': False, 'error': resultado.get('error') or 'No se pudo enviar el correo'}), 502
    seguros.marcar_enviado(form_id, canal='email')
    return jsonify({'ok': True, 'email_enmascarado': _enmascarar_email(email_dest)})


# ── Envío 1-clic desde la boleta (botón rápido del F2) ───────────────────────
# El F2 lee la boleta DTE del día (glosa+monto) de la web de DentiDesk con su
# propia sesión y la manda aquí. preparar = interpretación + resumen para la
# mini-confirmación en el panel F2; enviar = genera el PDF oficial y lo emailea.

@app.route('/api/seguro/preparar-desde-boleta', methods=['POST'])
@rate_limit('30 per minute')
def seguro_preparar_desde_boleta():
    """Body: {rut, items?:[{descripcion,valor}], glosa?, monto?, folio?, fecha?}.
    Modelo nuevo: si viene `items` (leídos del presupuesto por el F2), se copia CADA
    ítem tal cual (el estudio llega desglosado). Si solo viene glosa+monto del DTE,
    fallback a un único ítem. Devuelve la aseguradora del paciente + las filas."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.json or {}
    rut = (data.get('rut') or '').strip()
    if not rut:
        return jsonify({'ok': False, 'error': 'Falta el RUT'}), 400

    pref = seguros.paciente_seguro(rut) or {}
    aseg_key = pref.get('ultima_aseguradora')
    if not aseg_key:
        return jsonify({'ok': False, 'sin_aseguradora': True,
                        'error': 'El paciente no tiene aseguradora asignada. Usa "Elegir aseguradora" primero.'}), 409
    aseg = seguros.obtener_aseguradora(aseg_key) or {}

    fecha = (data.get('fecha') or seguros.ahora_chile().strftime('%d-%m-%Y'))
    # El detalle del presupuesto trae TODO el plan del paciente; se usa solo si suma
    # el total de la boleta, si no cae a 1 línea = glosa + total (ver items_de_boleta).
    items = seguros.items_de_boleta(data.get('items'), data.get('glosa', ''), data.get('monto'))
    filas = seguros.filas_desde_items(items, aseg_key, fecha=fecha)

    total = sum(int(f.get('valor') or 0) for f in filas)
    return jsonify({'ok': True, 'aseguradora': aseg_key,
                    'aseguradora_nombre': aseg.get('nombre', aseg_key),
                    'filas': filas, 'total': total,
                    'datos_extra': pref.get('datos_extra', {})})


@app.route('/api/seguro/enviar-desde-boleta', methods=['POST'])
@rate_limit('20 per minute')
def seguro_enviar_desde_boleta():
    """Body: {rut, nombre, apellido, email, telefono, doctor, id_agenda, folio,
    aseguradora, filas (las confirmadas en el F2), datos_extra?}. Genera el PDF
    oficial, lo envía por email (Cc recepción) y registra el historial."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.json or {}
    rut = (data.get('rut') or '').strip()
    aseg_key = (data.get('aseguradora') or '').strip()
    filas = data.get('filas') or []
    if not rut or not aseg_key or not filas:
        return jsonify({'ok': False, 'error': 'Faltan rut, aseguradora o filas'}), 400

    import pacientes as _pac
    rec = _pac.lookup(rut) or {}
    email_dest = (data.get('email') or rec.get('email') or '').strip()
    if '@' not in email_dest:
        return jsonify({'ok': False, 'error': 'El paciente no tiene email registrado'}), 400
    nombre = (data.get('nombre') or rec.get('nombres', '')).strip()
    apellido = (data.get('apellido') or rec.get('apellidos', '')).strip()

    # El F2 manda el TEXTO del doctor del modal ("Dr. Octavio Del Real S."),
    # no la key; resolver contra professional_name del scheduling_config.
    doctor_txt = (data.get('doctor') or '').strip()
    cfg = scheduling.load_config()
    doctores = {k: v for k, v in (cfg.get('doctores') or {}).items() if isinstance(v, dict)}
    doctor_key = doctor_txt if doctor_txt in doctores else ''
    if not doctor_key:
        txt_low = doctor_txt.lower()
        for k, v in doctores.items():
            pn = (v.get('professional_name') or '').lower()
            if pn and (pn in txt_low or txt_low in pn):
                doctor_key = k
                break
    doc_cfg = doctores.get(doctor_key)
    doctor_nombre = (f"Dr. {doc_cfg['professional_name']}"
                     if isinstance(doc_cfg, dict) and doc_cfg.get('professional_name')
                     else (doctor_txt or doctor_key))
    valores = seguros.armar_valores({
        'rut': rut, 'nombre': nombre, 'apellido': apellido,
        'email': email_dest, 'telefono': data.get('telefono', ''),
        'datos_extra': data.get('datos_extra') or (seguros.paciente_seguro(rut) or {}).get('datos_extra', {}),
        'doctor_nombre': doctor_nombre,
        'fecha_atencion': data.get('fecha_atencion', ''),
    }, filas)
    doc_datos = seguros.datos_doctor(doctor_key)
    valores['doctor_rut'] = doc_datos.get('rut', '')
    valores['doctor_especialidad'] = (doc_datos.get('especialidad')
                                      or ((doc_cfg or {}).get('especialidad', '') or '').title())
    if doc_datos.get('nombre_visible'):
        valores['doctor_nombre'] = doc_datos['nombre_visible']
        valores['doctor_nombres'], valores['doctor_apellidos'] = \
            seguros.partir_nombre_doctor(doc_datos['nombre_visible'])

    try:
        pdf_path = seguros.rellenar_pdf(aseg_key, valores, firma_doctor_key=doctor_key)
    except Exception as e:
        app.logger.error('seguro boleta: error generando PDF: %s', e)
        return jsonify({'ok': False, 'error': f'No se pudo generar el PDF: {e}'}), 500

    aseg = seguros.obtener_aseguradora(aseg_key) or {}
    paciente = {'nombres': nombre, 'apellidos': apellido, 'email': email_dest}
    resultado = notify.enviar_formulario_seguro(paciente, pdf_path,
                                                aseg.get('nombre', aseg_key),
                                                link_cambio=_link_cambio_aseguradora(rut))
    if not resultado.get('ok'):
        return jsonify({'ok': False, 'error': resultado.get('error') or 'No se pudo enviar el correo'}), 502

    form_id = seguros.crear_registro({
        'rut': rut, 'aseguradora': aseg_key, 'doctor': doctor_key,
        'prestaciones': filas, 'fecha_atencion': data.get('fecha_atencion', ''),
        'id_agenda': str(data.get('id_agenda', '')), 'pdf_path': pdf_path,
        'email': email_dest,
    })
    seguros.marcar_enviado(form_id, canal='email')
    return jsonify({'ok': True, 'form_id': form_id,
                    'email_enmascarado': _enmascarar_email(email_dest)})


# ── Auto-envío: la extensión vigila las boletas nuevas y las manda aquí ──────
# Envía SOLO si es "limpio" (aseguradora asignada + glosa reconocida + email);
# si no, avisa a la clínica por correo y deja la boleta para el botón del F2.
# Todo se resuelve server-side desde el RUT (la vigilancia no tiene el modal
# abierto): email/nombre de la base local, doctor del doctor_default configurado.

@app.route('/api/seguro/auto-desde-boleta', methods=['POST'])
@rate_limit('120 per minute')
def seguro_auto_desde_boleta():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.json or {}
    rut = (data.get('rut') or '').strip()
    glosa = data.get('glosa', '')
    folio = str(data.get('folio') or '').strip()
    if not rut:
        return jsonify({'ok': False, 'error': 'Falta el RUT'}), 400

    # INTERRUPTOR CENTRAL del auto-envío (panel → Seguros → Auto-envío). Vive en el
    # servidor a propósito: antes el toggle estaba en el ⚙ de CADA F2 (chrome.storage,
    # por navegador), así que apagarlo en un PC no apagaba los demás y no había forma
    # de cortar todo de una. Ahora la extensión siempre vigila y el servidor decide.
    # Silencioso: apagado no es un error, no avisa a recepción.
    if not seguros.get_auto_config().get('activo'):
        return jsonify({'ok': True, 'auto_apagado': True})

    # Anti-duplicado: si esta boleta ya generó un envío, no repetir.
    if folio and seguros.folio_ya_enviado(folio):
        return jsonify({'ok': True, 'ya_enviado': True})

    import pacientes as _pac
    rec = _pac.lookup(rut) or {}
    nombre_pac = f"{rec.get('nombres', '')} {rec.get('apellidos', '')}".strip() or rut

    def _pendiente(motivo, http=200):
        notify.avisar_recepcion_seguro_no_enviado(motivo, rut, glosa, folio, nombre_pac)
        return jsonify({'ok': False, 'pendiente': True, 'motivo': motivo}), http

    # Estado de la aseguradora del paciente. Ni "sin asignar" ni "no tiene seguro"
    # avisan a recepción: el primero es simplemente que nadie eligió su aseguradora
    # todavía (todos los pacientes viejos arrancan así), y el segundo es un opt-out
    # explícito. Solo se avisa cuando el paciente SÍ tiene aseguradora pero algo falla.
    estado = seguros.estado_aseguradora(rut)
    if estado == 'sin_asignar':
        return jsonify({'ok': True, 'sin_asignar': True}), 200
    if estado == 'sin_seguro':
        return jsonify({'ok': True, 'sin_seguro': True}), 200

    pref = seguros.paciente_seguro(rut) or {}
    aseg_key = pref.get('ultima_aseguradora')
    aseg = seguros.obtener_aseguradora(aseg_key) or {}

    fecha = (data.get('fecha') or seguros.ahora_chile().strftime('%d-%m-%Y'))
    # Solo los ítems que cuadran con la boleta: el detalle del presupuesto trae todo
    # el plan del paciente, así que se usa desglosado solo si suma el total del DTE;
    # si no, 1 línea = glosa + total (ver seguros.items_de_boleta).
    items = seguros.items_de_boleta(data.get('items'), glosa, data.get('monto'))

    # Regla del auto-envío: solo manda solo si TODAS las glosas de la boleta ya se
    # conocían. Si aparece una nueva, la deja creada en el panel (para configurarla)
    # pero NO envía — avisa a recepción para que lo revise a mano desde el F2.
    clasif = seguros.clasificar_items(items)
    if clasif['nuevos']:
        seguros.registrar_glosas(items)
        return _pendiente('glosa_nueva')

    filas = seguros.filas_desde_items(items, aseg_key, fecha=fecha)
    if not filas:
        return _pendiente('glosa')

    email_dest = (rec.get('email') or '').strip()
    if '@' not in email_dest:
        return _pendiente('sin_email')

    cfg = scheduling.load_config()
    # El doctor del formulario debe ser QUIEN ATENDIÓ al paciente el día de la boleta
    # (o el último que lo vio si la boleta se emitió un día sin atención). La boleta no
    # trae el doctor, así que se resuelve por la agenda de DentiDesk; el "doctor por
    # defecto" del panel queda SOLO como último recurso.
    doctor_key = (dentidesk.doctor_de_paciente(rut, data.get('fecha', ''), cfg)
                  or seguros.get_auto_config().get('doctor_default', ''))
    # Un formulario de reembolso SIN el odontólogo tratante (nombre, RUT y firma+
    # timbre) es inválido para la aseguradora. Si no se pudo resolver un doctor con
    # firma cargada, NO se manda un formulario incompleto: se avisa a recepción para
    # que lo emita a mano desde el F2.
    if not doctor_key or not seguros.firma_de_doctor(doctor_key):
        return _pendiente('sin_doctor')
    doc_cfg = (cfg.get('doctores') or {}).get(doctor_key) if doctor_key else None
    doctor_nombre = (f"Dr. {doc_cfg['professional_name']}"
                     if isinstance(doc_cfg, dict) and doc_cfg.get('professional_name')
                     else '')
    valores = seguros.armar_valores({
        'rut': rut, 'nombre': rec.get('nombres', ''), 'apellido': rec.get('apellidos', ''),
        'email': email_dest, 'telefono': rec.get('telefono', ''),
        'datos_extra': pref.get('datos_extra', {}),
        'doctor_nombre': doctor_nombre,
        'fecha_atencion': (data.get('fecha') or ''),
    }, filas)
    if doctor_key:
        doc_datos = seguros.datos_doctor(doctor_key)
        valores['doctor_rut'] = doc_datos.get('rut', '')
        valores['doctor_especialidad'] = (doc_datos.get('especialidad')
                                          or ((doc_cfg or {}).get('especialidad', '') or '').title())
        if doc_datos.get('nombre_visible'):
            valores['doctor_nombre'] = doc_datos['nombre_visible']
            valores['doctor_nombres'], valores['doctor_apellidos'] = \
                seguros.partir_nombre_doctor(doc_datos['nombre_visible'])

    try:
        pdf_path = seguros.rellenar_pdf(aseg_key, valores, firma_doctor_key=doctor_key or None)
    except Exception as e:
        app.logger.error('seguro auto: error PDF: %s', e)
        return _pendiente('error_pdf')

    paciente = {'nombres': rec.get('nombres', ''), 'apellidos': rec.get('apellidos', ''),
                'email': email_dest}
    resultado = notify.enviar_formulario_seguro(paciente, pdf_path,
                                                aseg.get('nombre', aseg_key),
                                                link_cambio=_link_cambio_aseguradora(rut))
    if not resultado.get('ok'):
        return _pendiente('error_envio')

    form_id = seguros.crear_registro({
        'rut': rut, 'aseguradora': aseg_key, 'doctor': doctor_key,
        'prestaciones': filas, 'fecha_atencion': data.get('fecha', ''),
        'folio': folio, 'origen': 'auto', 'pdf_path': pdf_path, 'email': email_dest,
    })
    seguros.marcar_enviado(form_id, canal='email')
    app.logger.info('seguro auto enviado: folio %s -> %s (%s)', folio, nombre_pac, aseg_key)
    return jsonify({'ok': True, 'form_id': form_id,
                    'email_enmascarado': _enmascarar_email(email_dest)})


@app.route('/api/seguro/auto-config', methods=['GET', 'POST'])
def seguro_auto_config():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    if request.method == 'POST':
        data = request.json or {}
        seguros.set_auto_config(activo=data.get('activo'),
                                doctor_default=data.get('doctor_default'))
    return jsonify({'ok': True, **seguros.get_auto_config()})


# ── El paciente actualiza su aseguradora (link público del correo) ───────────
# Dos endpoints PÚBLICOS (token opaco en la URL, sin ADMIN_TOKEN): uno de lectura
# para prellenar la página, otro de escritura que guarda la nueva aseguradora y,
# si el paciente tiene una boleta reciente, le REENVÍA el formulario corregido.

def _seguro_reenviar_ultimo(rut, aseg_key):
    """Regenera y reenvía el formulario del ÚLTIMO registro del paciente con la
    aseguradora `aseg_key` nueva (reusa sus prestaciones/doctor/fecha). Devuelve
    {'reenviado': bool, 'email_enmascarado'?}. No lanza: si no hay boleta reciente
    o el email no sirve, simplemente no reenvía."""
    regs = [r for r in seguros.listar_registros(rut=rut) if r.get('prestaciones')]
    if not regs:
        return {'reenviado': False}
    reg = regs[0]
    filas = reg.get('prestaciones') or []
    doctor_key = reg.get('doctor') or ''

    import pacientes as _pac
    rec = _pac.lookup(rut) or {}
    email_dest = (rec.get('email') or reg.get('email') or '').strip()
    if '@' not in email_dest:
        return {'reenviado': False}

    cfg = scheduling.load_config()
    doc_cfg = (cfg.get('doctores') or {}).get(doctor_key) if doctor_key else None
    doctor_nombre = (f"Dr. {doc_cfg['professional_name']}"
                     if isinstance(doc_cfg, dict) and doc_cfg.get('professional_name')
                     else '')
    valores = seguros.armar_valores({
        'rut': rut, 'nombre': rec.get('nombres', ''), 'apellido': rec.get('apellidos', ''),
        'email': email_dest, 'telefono': rec.get('telefono', ''),
        'datos_extra': (seguros.paciente_seguro(rut) or {}).get('datos_extra', {}),
        'doctor_nombre': doctor_nombre,
        'fecha_atencion': reg.get('fecha_atencion', ''),
    }, filas)
    if doctor_key:
        doc_datos = seguros.datos_doctor(doctor_key)
        valores['doctor_rut'] = doc_datos.get('rut', '')
        valores['doctor_especialidad'] = (doc_datos.get('especialidad')
                                          or ((doc_cfg or {}).get('especialidad', '') or '').title())
        if doc_datos.get('nombre_visible'):
            valores['doctor_nombre'] = doc_datos['nombre_visible']
            valores['doctor_nombres'], valores['doctor_apellidos'] = \
                seguros.partir_nombre_doctor(doc_datos['nombre_visible'])

    try:
        pdf_path = seguros.rellenar_pdf(aseg_key, valores, firma_doctor_key=doctor_key or None)
    except Exception as e:
        app.logger.error('seguro reenvio: error PDF: %s', e)
        return {'reenviado': False}

    aseg = seguros.obtener_aseguradora(aseg_key) or {}
    paciente = {'nombres': rec.get('nombres', ''), 'apellidos': rec.get('apellidos', ''),
                'email': email_dest}
    resultado = notify.enviar_formulario_seguro(
        paciente, pdf_path, aseg.get('nombre', aseg_key),
        link_cambio=_link_cambio_aseguradora(rut))
    if not resultado.get('ok'):
        return {'reenviado': False}
    form_id = seguros.crear_registro({
        'rut': rut, 'aseguradora': aseg_key, 'doctor': doctor_key,
        'prestaciones': filas, 'fecha_atencion': reg.get('fecha_atencion', ''),
        'origen': 'cambio_paciente', 'pdf_path': pdf_path, 'email': email_dest,
    })
    seguros.marcar_enviado(form_id, canal='email')
    return {'reenviado': True, 'email_enmascarado': _enmascarar_email(email_dest)}


@app.route('/api/seguro/link-info', methods=['GET'])
@rate_limit('10 per minute')
def seguro_link_info():
    """PÚBLICO: prellenado de la página 'Actualizar mi aseguradora'. Solo devuelve
    el primer nombre (para que el paciente sepa que es su ficha) + la aseguradora
    actual y el catálogo de opciones. Nunca RUT/email/teléfono."""
    res = link_aseguradora.resolver(request.args.get('token', ''))
    if not res.get('ok'):
        return jsonify({'ok': False, 'motivo': res.get('motivo', 'no_existe')}), 200
    import pacientes as _pac
    rut = res['rut']
    rec = _pac.lookup(rut) or {}
    estado = seguros.estado_aseguradora(rut)
    actual = (seguros.paciente_seguro(rut) or {}).get('ultima_aseguradora')
    opciones = [{'key': a['key'], 'nombre': a.get('nombre', a['key'])}
                for a in seguros.listar_aseguradoras()]
    return jsonify({
        'ok': True,
        'nombre': _pac.display(rec).get('nombres', ''),
        'estado': estado,
        'aseguradora_actual': actual if estado == 'asignada' else '',
        'opciones': opciones,
        'sin_seguro_valor': seguros.SIN_SEGURO,
    })


@app.route('/api/seguro/actualizar-aseguradora', methods=['POST'])
@rate_limit('10 per minute')
def seguro_actualizar_aseguradora():
    """PÚBLICO: el paciente guarda su nueva aseguradora. Valida el token, guarda,
    lo sella como usado y —si tiene una boleta reciente— reenvía el formulario
    corregido. Body: {token, aseguradora}. `aseguradora` = key válida o SIN_SEGURO."""
    data = request.json or {}
    res = link_aseguradora.resolver((data.get('token') or '').strip())
    if not res.get('ok'):
        return jsonify({'ok': False, 'motivo': res.get('motivo', 'no_existe')}), 200
    rut = res['rut']
    aseg_key = (data.get('aseguradora') or '').strip()

    validas = {a['key'] for a in seguros.listar_aseguradoras(solo_activas=False)}
    validas.add(seguros.SIN_SEGURO)
    if aseg_key not in validas:
        return jsonify({'ok': False, 'error': 'Elige una compañía de la lista'}), 400

    seguros.guardar_paciente_seguro(rut, aseguradora=aseg_key)

    salida = {'ok': True, 'reenviado': False}
    if aseg_key != seguros.SIN_SEGURO:
        try:
            salida.update(_seguro_reenviar_ultimo(rut, aseg_key))
        except Exception as e:
            app.logger.error('seguro actualizar: reenvio falló: %s', e)
    # Solo se sella el link cuando se reenvió el formulario (ese correo ya trae un
    # link fresco). Si no se reenvió (declaró "sin seguro" o no hay boleta reciente),
    # el link queda utilizable hasta vencer para que el paciente pueda corregirse.
    if salida.get('reenviado'):
        link_aseguradora.marcar_usado((data.get('token') or '').strip())
    return jsonify(salida)


# ── Administración (pestaña "Seguros" del panel) ─────────────────────────────

@app.route('/api/seguro/admin/aseguradoras', methods=['GET', 'POST'])
def seguro_admin_aseguradoras():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    if request.method == 'GET':
        return jsonify({'ok': True, 'aseguradoras': seguros.listar_aseguradoras(solo_activas=False)})
    data = request.json or {}
    key = re.sub(r'[^a-z0-9_]', '', (data.get('key') or '').strip().lower().replace(' ', '_'))
    if not key:
        return jsonify({'ok': False, 'error': 'Falta la key de la aseguradora'}), 400
    campos = {k: v for k, v in data.items()
              if k in ('nombre', 'activa', 'tipo_plantilla', 'mapeo_campos',
                       'max_prestaciones_por_form', 'tapar')}
    seguros.guardar_aseguradora(key, campos)
    return jsonify({'ok': True, 'key': key})


@app.route('/api/seguro/admin/aseguradora/plantilla', methods=['POST'])
def seguro_admin_plantilla():
    """Sube el PDF oficial de una aseguradora (multipart: file + key)."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    f = request.files.get('file')
    key = re.sub(r'[^a-z0-9_]', '', (request.form.get('key') or '').strip().lower())
    if not f or not key:
        return jsonify({'ok': False, 'error': 'Faltan el archivo o la key'}), 400
    if not (f.filename or '').lower().endswith('.pdf'):
        return jsonify({'ok': False, 'error': 'La plantilla debe ser un PDF'}), 400
    seguros.PLANTILLAS_DIR.mkdir(parents=True, exist_ok=True)
    nombre = f'{key}.pdf'  # una plantilla por aseguradora, se reemplaza al subir otra
    f.save(str(seguros.PLANTILLAS_DIR / nombre))
    seguros.guardar_aseguradora(key, {'plantilla_pdf': nombre})
    return jsonify({'ok': True, 'plantilla_pdf': nombre})


@app.route('/api/seguro/admin/aseguradora/campos-acroform', methods=['GET'])
def seguro_admin_campos_acroform():
    """Lista los campos AcroForm reales del PDF subido, para armar el mapeo
    con <select> en el panel (sin coordenadas)."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    campos = seguros.campos_acroform(request.args.get('aseguradora', ''))
    if campos is None:
        return jsonify({'ok': False, 'error': 'Esa aseguradora no tiene plantilla subida'}), 404
    return jsonify({'ok': True, 'campos': campos})


@app.route('/api/seguro/admin/prestaciones', methods=['GET', 'POST'])
def seguro_admin_prestaciones():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    if request.method == 'GET':
        return jsonify({'ok': True,
                        'prestaciones': seguros.listar_prestaciones(solo_activas=False),
                        'mapeo': seguros.mapeo_prestaciones()})
    data = request.json or {}
    # Modelo nuevo: la prestación NO lleva precio (lo pone la boleta) ni motivos.
    # 'glosas_boleta' = patrones OPCIONALES para agrupar variantes de glosa.
    prest_id = seguros.guardar_prestacion(data.get('id'), {
        k: v for k, v in data.items()
        if k in ('nombre', 'activa', 'glosas_boleta', 'glosa_original')})
    return jsonify({'ok': True, 'id': prest_id})


@app.route('/api/seguro/admin/mapeo-prestaciones', methods=['POST'])
def seguro_admin_mapeo_prestaciones():
    """Body: {prest_id, aseguradora, items: [{codigo, descripcion}, ...]}."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.json or {}
    if not data.get('prest_id') or not data.get('aseguradora'):
        return jsonify({'ok': False, 'error': 'Faltan prest_id o aseguradora'}), 400
    seguros.guardar_mapeo_prestacion(data['prest_id'], data['aseguradora'],
                                     data.get('items') or [])
    return jsonify({'ok': True})


@app.route('/api/seguro/admin/firma', methods=['GET', 'POST'])
def seguro_admin_firma():
    """POST multipart: file + doctor (key) + nombre_visible. GET: lista firmas."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    if request.method == 'GET':
        return jsonify({'ok': True, 'firmas': seguros.listar_firmas()})
    f = request.files.get('file')
    doctor = re.sub(r'[^a-z0-9_]', '', (request.form.get('doctor') or '').strip().lower())
    if not f or not doctor:
        return jsonify({'ok': False, 'error': 'Faltan el archivo o el doctor'}), 400
    ext = os.path.splitext(f.filename or '')[1].lower()
    if ext not in ('.png', '.jpg', '.jpeg', '.webp'):
        return jsonify({'ok': False, 'error': 'La firma debe ser una imagen (png/jpg/webp)'}), 400
    seguros.FIRMAS_DIR.mkdir(parents=True, exist_ok=True)
    nombre = f'{doctor}{ext}'
    f.save(str(seguros.FIRMAS_DIR / nombre))
    seguros.guardar_firma(doctor, request.form.get('nombre_visible', doctor.title()), nombre,
                          rut=request.form.get('rut') or None,
                          especialidad=request.form.get('especialidad') or None)
    return jsonify({'ok': True, 'imagen': nombre})


@app.route('/api/seguro/admin/historial', methods=['GET'])
def seguro_admin_historial():
    """Historial de formularios para la pestana Seguros del panel.

    El registro guarda solo el RUT, asi que aca se le agrega el NOMBRE del
    paciente: sin eso no hay forma de buscar "a quien se le envio" (fue
    justamente lo que impidio revisar un reclamo). Tambien se calcula el total
    y si el PDF sigue en disco, para saber si se puede reenviar."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import pacientes as _pac
    items = seguros.listar_registros(estado=request.args.get('estado') or None,
                                     rut=request.args.get('rut') or None)
    nombres = _pac.nombres_de([i.get('rut', '') for i in items])
    for i in items:
        rut = ''.join(c for c in (i.get('rut') or '').upper() if c.isdigit() or c == 'K')
        i['nombre'] = nombres.get(rut, '')
        i['total'] = sum(int(p.get('valor') or 0) for p in (i.get('prestaciones') or []))
        i['n_prestaciones'] = len(i.get('prestaciones') or [])
        i['pdf_disponible'] = bool(i.get('pdf_path') and os.path.exists(i['pdf_path']))
        i.pop('pdf_path', None)          # ruta interna del servidor: no sale al panel
    return jsonify({'ok': True, 'items': items,
                    'resumen': _seguro_resumen_historial(items)})


def _seguro_resumen_historial(items):
    """Contadores para la cabecera de la pestana. 'sin_enviar' son los que
    quedaron en 'generado': se vio la vista previa y nunca se apreto enviar."""
    mes = fechas.ahora_chile().strftime('%Y-%m')
    enviados = [i for i in items if i.get('estado') == 'enviado']
    sin_enviar = [i for i in items if i.get('estado') != 'enviado']
    return {
        'total': len(items),
        'enviados': len(enviados),
        'sin_enviar': len(sin_enviar),
        'este_mes': sum(1 for i in enviados if (i.get('enviado') or '')[:7] == mes),
        'pacientes': len({i.get('rut') for i in items if i.get('rut')}),
    }


@app.route('/api/seguro/admin/compactar-borradores', methods=['POST'])
def seguro_admin_compactar():
    """Deja un solo borrador por formulario en el historial que ya quedo lleno
    de vistas previas repetidas (ver seguros.compactar_borradores). No toca
    nada de lo ya enviado y se puede correr las veces que sea."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    return jsonify({'ok': True, **seguros.compactar_borradores()})


@app.route('/api/seguro/admin/pdf-link', methods=['GET'])
def seguro_admin_pdf_link():
    """Link temporal para abrir el PDF de un formulario desde el panel. El PDF
    se sirve por /api/seguro/pdf, que se autentica con un token firmado en la
    URL (un iframe o una pestana nueva no mandan headers)."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    form_id = (request.args.get('form_id') or '').strip()
    item = seguros.obtener_registro(form_id)
    if not item:
        return jsonify({'ok': False, 'error': 'Formulario no encontrado'}), 404
    if not item.get('pdf_path') or not os.path.exists(item['pdf_path']):
        return jsonify({'ok': False, 'error': 'El PDF ya no esta en el servidor'}), 404
    return jsonify({'ok': True, 'url': '/api/seguro/pdf?token=' + seguros.generar_token_pdf(form_id)})


# ══════════════════════════════════════════════════════════════════════════════
# CONTROL DENTAL  (recordatorio de control dental — módulo control_dental.py)
# ══════════════════════════════════════════════════════════════════════════════
#
# Recordatorio por EMAIL (no WhatsApp -- no requiere plantilla de Meta ni tiene
# tope de frecuencia) a pacientes con aparatos fijos/alineadores para que vayan
# a su dentista general cada ~6 meses (limpieza/revision de caries). A
# diferencia de recaptacion.py (dispara a mano desde el F2 por cada paciente),
# aca la inscripcion es AUTOMATICA: un barrido diario de la agenda de
# DentiDesk detecta solo instalaciones y retiros (ver control_dental.py).

@app.route('/api/control-dental/paciente', methods=['GET'])
def control_dental_paciente_get():
    """F2: estado del paciente en control dental (inscrito, tipo, proximo
    envio, frecuencia, historial de envios, no_molestar). Si no esta
    inscrito devuelve {'ok': True, 'inscrito': False} -- NO un error -- para
    que el F2 ofrezca el boton 'Inscribir'."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    rut = request.args.get('rut', '')
    if not rut:
        return jsonify({'ok': False, 'error': 'Falta el RUT'}), 400
    clave = control_dental._rut_key(rut)
    reg = control_dental._load_registro()
    no_molestar = control_dental.en_no_molestar(rut)
    p = (reg.get('inscritos') or {}).get(clave)
    if not p:
        return jsonify({'ok': True, 'inscrito': False, 'no_molestar': no_molestar})
    return jsonify({'ok': True, 'inscrito': True, 'rut': clave, 'no_molestar': no_molestar, **p})


@app.route('/api/control-dental/paciente', methods=['POST'])
def control_dental_paciente_post():
    """F2: ajusta a mano un inscrito (activar/desactivar, frecuencia, o
    correr la fecha base -- ej. 'el paciente fue al dentista el 2026-04-15')
    o inscribe uno nuevo manualmente si 'inscribir' viene en true. Cualquier
    llamada aca marca bloqueo_manual=True (lo hace control_dental.set_manual)
    -- es, por definicion, la asistente tocando al paciente a mano."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.json or {}
    rut = (data.get('rut') or '').strip()
    if not rut:
        return jsonify({'ok': False, 'error': 'Falta el RUT'}), 400

    clave = control_dental._rut_key(rut)
    reg = control_dental._load_registro()
    existe = clave in (reg.get('inscritos') or {})

    if not existe:
        if not data.get('inscribir'):
            return jsonify({'ok': False, 'error': 'El paciente no esta inscrito en control dental'}), 404
        hoy = fechas.hoy_chile().isoformat()
        control_dental.inscribir(
            rut, data.get('nombre', ''), data.get('email', ''), 'manual',
            hoy, '', 'Inscripcion manual (F2)', '', manual=True)

    p = control_dental.set_manual(
        rut,
        activo=data.get('activo'),
        frecuencia_meses=data.get('frecuencia_meses'),
        fecha_base=data.get('fecha_base'),
    )
    if p is None:
        return jsonify({'ok': False, 'error': 'No se pudo actualizar el registro'}), 500
    return jsonify({'ok': True, 'rut': clave, **p})


@app.route('/api/control-dental/no-molestar', methods=['POST'])
def control_dental_no_molestar():
    """F2/panel: boton 'No volver a recordar' (y su reverso)."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.json or {}
    rut = (data.get('rut') or '').strip()
    if not rut:
        return jsonify({'ok': False, 'error': 'Falta el RUT'}), 400
    if data.get('quitar'):
        lista = control_dental.quitar_no_molestar(rut)
    else:
        lista = control_dental.agregar_no_molestar(rut)
    return jsonify({'ok': True, 'no_molestar': lista})


@app.route('/api/control-dental/config', methods=['GET', 'POST'])
def control_dental_config():
    """Panel: ver/editar la config (activo, frecuencia, hora de envio, tope
    diario, meses sin actividad antes de pausar)."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    if request.method == 'POST':
        cfg = control_dental.save_config(request.json or {})
    else:
        cfg = control_dental.load_config()
    return jsonify({'ok': True, 'config': cfg})


@app.route('/api/control-dental/inscritos', methods=['GET'])
def control_dental_inscritos():
    """Panel: tabla de inscritos, opcionalmente filtrada por estado (activo,
    dado_de_baja, sin_email, pausado_inactivo, desactivado_manual)."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    return jsonify({'ok': True, 'items': control_dental.listar(request.args.get('estado') or None)})


@app.route('/api/control-dental/historial', methods=['GET'])
def control_dental_historial():
    """Panel: envios recientes (mas nuevo primero)."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    try:
        limite = int(request.args.get('limite', 100))
    except (TypeError, ValueError):
        limite = 100
    return jsonify({'ok': True, 'items': control_dental.historial(limite)})


@app.route('/api/control-dental/backfill', methods=['POST'])
def control_dental_backfill():
    """Panel: 'Inscribir cartera actual (N meses atras)'. Son ~130 consultas
    a DentiDesk (barre N meses hacia atras, dias habiles) -- correrlo dentro
    del request bloquearia al cliente varios segundos/minutos, asi que se
    lanza en un hilo daemon y se responde de inmediato; el resultado queda
    en el log de Render."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    cfg_dd = scheduling.load_config()
    if not cfg_dd['dentidesk']['enabled']:
        return jsonify({'ok': False, 'error': 'Modo demo: sin credenciales DentiDesk'}), 400
    data = request.json or {}
    try:
        meses = int(data.get('meses', 6))
    except (TypeError, ValueError):
        meses = 6

    def job():
        try:
            r = control_dental.backfill(meses=meses)
            print('[control-dental] backfill:', r)
        except Exception as e:
            print('[control-dental] error en backfill:', e)
    _threading.Thread(target=job, daemon=True).start()
    return jsonify({'ok': True, 'iniciado': True})


@app.route('/api/control-dental/run', methods=['POST'])
def control_dental_run():
    """Corre a mano el barrido + envio (para probar) -- respeta el mismo
    anti-duplicados que el loop automatico (_loop_control_dental)."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    cfg_cd = control_dental.load_config()
    r = _procesar_control_dental(cfg_cd, fechas.hoy_chile())
    return jsonify({'ok': True, **r})


@app.route('/api/control-dental/motivo', methods=['POST'])
def control_dental_motivo():
    """Panel: clasificar un Reason visto en la agenda que no calzo con
    ninguna categoria (queda en cfg['motivos_extra'], sin esperar un
    deploy)."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.json or {}
    reason = (data.get('reason') or '').strip()
    categoria = (data.get('categoria') or '').strip()
    if not reason or not categoria:
        return jsonify({'ok': False, 'error': 'Falta reason o categoria'}), 400
    control_dental.clasificar_motivo_desconocido(reason, categoria)
    return jsonify({'ok': True})


@app.route('/api/control-dental/test', methods=['POST'])
def control_dental_test():
    """Envia el email de control dental de prueba a una direccion cualquiera
    (protegido por ADMIN_TOKEN). Mismo espiritu que /api/whatsapp/test: poder
    ver como queda el correo SIN inscribir a un paciente real ni esperar a que
    a alguien le toque su ciclo de 6 meses.

    Body JSON: { email, nombre?, frecuencia_meses? }

    Manda el correo DE VERDAD (no es un simulacro), asi que el destinatario
    tiene que ser de la clinica. Usa exactamente la misma funcion que el
    scheduler, para que lo que se ve en la prueba sea lo que le llega al
    paciente."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.json or {}
    email = (data.get('email') or '').strip()
    if '@' not in email:
        return jsonify({'ok': False, 'error': 'Falta un email valido'}), 400
    try:
        frecuencia = int(data.get('frecuencia_meses') or 6)
    except (TypeError, ValueError):
        frecuencia = 6
    paciente = {
        'rut': (data.get('rut') or '').strip(),
        'nombre': (data.get('nombre') or 'Paciente de Prueba').strip(),
        'email': email,
        'frecuencia_meses': frecuencia,
    }
    resultado = notify.enviar_recordatorio_control_dental(paciente)
    if not resultado.get('ok'):
        return jsonify({'ok': False, 'error': resultado.get('error') or 'No se pudo enviar'}), 502
    # Se devuelve el saludo que se uso (y si se resolvio contra una ficha real)
    # porque sin eso la prueba engaña: sin RUT el saludo cae al generico
    # "Estimado/a" y parece que al paciente le fuera a llegar asi, cuando en un
    # envio real el RUT siempre va y sale "Estimado" o "Estimada".
    import pacientes  # perezoso, igual que el resto de server.py
    sufijo = pacientes.saludo(paciente['rut']) if paciente['rut'] else ''
    return jsonify({
        'ok': True,
        'enviado_a': email,
        'saludo': f'Estimad{sufijo}' if sufijo else 'Estimado/a',
        'ficha_encontrada': bool(paciente['rut'] and pacientes.lookup(paciente['rut'])),
    })


@app.route('/api/control-dental/proximos', methods=['GET'])
def control_dental_proximos():
    """Pacientes a los que se les ENVIARA el recordatorio dental en/antes de
    'fecha' (query, YYYY-MM-DD; default hoy), opcionalmente de un 'doctor'
    (query, subcadena del profesional que instalo los aparatos). Lo usa el
    reporte diario de evoluciones del Dr. Alberto para incluir "a estos
    pacientes tuyos les llega el recordatorio dental manana". Solo lectura."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from datetime import date as _date
    fecha_arg = (request.args.get('fecha') or '').strip()
    try:
        fecha = _date.fromisoformat(fecha_arg) if fecha_arg else None
    except ValueError:
        return jsonify({'ok': False, 'error': 'fecha invalida (usar YYYY-MM-DD)'}), 400
    doctor = (request.args.get('doctor') or '').strip() or None
    items = control_dental.proximos_envios(fecha=fecha, doctor=doctor)
    # Se devuelve solo lo que el reporte necesita (sin volcar todo el registro).
    campos = ('rut', 'nombre', 'email', 'doctor', 'tipo', 'motivo_inicio',
              'fecha_inicio', 'proximo_envio', 'frecuencia_meses')
    return jsonify({'ok': True, 'items': [{k: p.get(k) for k in campos} for p in items]})


@app.route('/api/control-dental/motivos-desconocidos', methods=['GET'])
def control_dental_motivos_desconocidos():
    """Panel: los Reason que el barrido vio en la agenda y no supo clasificar,
    con cuantas veces aparecieron y cuando fue la ultima. Alimenta la card que
    deja clasificarlos desde el panel (POST /api/control-dental/motivo), asi
    los motivos ambiguos del diccionario de DentiDesk (Aligner/Essix, Placa,
    Disyuntor, Cementar Bracket, Reinicio) se van resolviendo con datos reales
    en vez de a puro criterio."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    desconocidos = control_dental.motivos_desconocidos() or {}
    # Los mas frecuentes primero: son los que mas rinde clasificar.
    items = sorted(
        ({'reason': r, 'n': (info or {}).get('n', 0), 'ultima': (info or {}).get('ultima', '')}
         for r, info in desconocidos.items()),
        key=lambda x: x['n'], reverse=True)
    return jsonify({'ok': True, 'motivos': items})


# ══════════════════════════════════════════════════════════════════════════════
# FOTOS POST-TRATAMIENTO / COLLAGE  ── modulo fotos_finales.py
# ══════════════════════════════════════════════════════════════════════════════
#
# Avisa al doctor cuando un paciente vino al control post-retiro (el control en
# que se le toman las fotos con las encias ya sanas), para que arme el collage
# antes/despues. Se ubica junto a CONTROL DENTAL a proposito: mismo molde de
# barrido diario + backfill + motivos clasificables sin deploy.
# TODOS los endpoints con ADMIN_TOKEN: exponen nombre y RUT de pacientes.

def _procesar_fotos_finales(cfg_ff, hoy):
    """Barrido + envio del aviso de collage. Devuelve un resumen para el log.

    El envio marca 'avisados' SOLO si el correo salio: si SMTP falla, los
    candidatos siguen pendientes y se reintentan al dia siguiente en vez de
    perderse (mismo criterio que _procesar_control_dental)."""
    r = fotos_finales.barrer(cfg_ff)
    lista = fotos_finales.pendientes(cfg_ff)
    if not lista:
        return {**r, 'enviados': 0, 'correo': 'sin candidatos'}

    email, motivo = psq.email_doctor(cfg_ff.get('doctor_key', '')), 'doctor'
    if not email:
        # Nunca falla en silencio: si el doctor no tiene EMAIL_<DOC_KEY>
        # configurado en Render, el aviso igual llega a recepcion.
        email, motivo = psq.EMAIL_RESPALDO, 'sin_email_doctor'
    res = notify.avisar_collage_pendiente(email, lista)
    if not res.get('ok'):
        return {**r, 'enviados': 0, 'correo': f"error: {res.get('error')}"}
    fotos_finales.marcar_avisados([p['rut'] for p in lista], hoy)
    return {**r, 'enviados': len(lista), 'correo': motivo, 'destino': email}


@app.route('/api/fotos-finales/config', methods=['GET', 'POST'])
def fotos_finales_config():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    if request.method == 'POST':
        cfg = fotos_finales.save_config(request.json or {})
    else:
        cfg = fotos_finales.load_config()
    return jsonify({'ok': True, 'config': cfg, 'resumen': fotos_finales.resumen(),
                    'email_doctor': bool(psq.email_doctor(cfg.get('doctor_key', '')))})


@app.route('/api/fotos-finales/pendientes', methods=['GET'])
def fotos_finales_pendientes():
    """Los candidatos que saldrian en el proximo correo (sin enviarlo)."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    return jsonify({'ok': True, 'pendientes': fotos_finales.pendientes()})


@app.route('/api/fotos-finales/run', methods=['POST'])
def fotos_finales_run():
    """Corre a mano el barrido + envio (para probar). Ignora cfg['activo'] --
    igual que /api/control-dental/run-- pero respeta el anti-duplicados."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    cfg_ff = fotos_finales.load_config()
    return jsonify({'ok': True, **_procesar_fotos_finales(cfg_ff, fechas.hoy_chile())})


@app.route('/api/fotos-finales/backfill', methods=['POST'])
def fotos_finales_backfill():
    """One-off: siembra los retiros de los ultimos N meses SIN generar avisos.
    Son ~130 consultas a DentiDesk, asi que corre en un hilo (molde de
    /api/control-dental/backfill) y el resultado queda en el log de Render."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    cfg_dd = scheduling.load_config()
    if not cfg_dd['dentidesk']['enabled']:
        return jsonify({'ok': False, 'error': 'Modo demo: sin credenciales DentiDesk'}), 400
    try:
        meses = int((request.json or {}).get('meses', 6))
    except (TypeError, ValueError):
        meses = 6

    def job():
        try:
            print('[fotos-finales] backfill:', fotos_finales.backfill(meses=meses))
        except Exception as e:
            print('[fotos-finales] error en backfill:', e)
    _threading.Thread(target=job, daemon=True).start()
    return jsonify({'ok': True, 'iniciado': True})


@app.route('/api/fotos-finales/historial', methods=['GET'])
def fotos_finales_historial():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    return jsonify({'ok': True, 'historial': fotos_finales.historial(),
                    'motivos_desconocidos': fotos_finales.motivos_desconocidos()})


@app.route('/api/fotos-finales/descartar', methods=['POST'])
def fotos_finales_descartar():
    """El doctor decide que ese caso no lleva collage: sale de pendientes y no
    se vuelve a proponer."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    rut = ((request.json or {}).get('rut') or '').strip()
    if not rut:
        return jsonify({'ok': False, 'error': 'Falta el RUT'}), 400
    return jsonify({'ok': True, 'descartado': fotos_finales.descartar(rut)})


@app.route('/api/fotos-finales/watchlist', methods=['GET', 'POST'])
def fotos_finales_watchlist():
    """Inscripcion manual: 'cuando venga este paciente, recuerdamelo'. La
    proxima cita atendida suya dispara el aviso sin exigir un retiro previo
    (su retiro puede ser anterior a que existiera este sistema)."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    if request.method == 'POST':
        data = request.json or {}
        rut = (data.get('rut') or '').strip()
        if not rut:
            return jsonify({'ok': False, 'error': 'Falta el RUT'}), 400
        if not fotos_finales.agregar_watchlist(rut, data.get('nombre', ''), data.get('nota', '')):
            return jsonify({'ok': False, 'error': 'RUT invalido'}), 400
    return jsonify({'ok': True, 'watchlist': fotos_finales.listar_watchlist()})


@app.route('/api/fotos-finales/watchlist/quitar', methods=['POST'])
def fotos_finales_watchlist_quitar():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    rut = ((request.json or {}).get('rut') or '').strip()
    if not rut:
        return jsonify({'ok': False, 'error': 'Falta el RUT'}), 400
    return jsonify({'ok': True, 'quitado': fotos_finales.quitar_watchlist(rut)})


@app.route('/api/fotos-finales/buscar-paciente', methods=['GET'])
def fotos_finales_buscar_paciente():
    """Buscador por nombre para inscribir en la watchlist diciendo el nombre
    (ej. 'juan perez'), sin tener el RUT a mano."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import pacientes
    q = (request.args.get('q') or '').strip()
    if len(q) < 3:
        return jsonify({'ok': False, 'error': 'Escribe al menos 3 letras'}), 400
    return jsonify({'ok': True, 'pacientes': pacientes.buscar_por_nombre(q)})


# ══════════════════════════════════════════════════════════════════════════════
# ORDENAR FOTOS (observador de DIGITAL1) ── Claude Code Playground\ordenar-fotos
# ══════════════════════════════════════════════════════════════════════════════
#
# El observador corre en DIGITAL1, solo MIRA cómo las asistentes ordenan las fotos
# y predice a quién corresponde cada sesión antes de que lo hagan. Estas dos rutas
# son lo único que necesita del backend: la agenda del día (para cruzar la hora de
# la foto con las citas) y mandar un correo sin guardar credenciales SMTP allá.
# Su estado vive en DIGITAL1 (son fotos de pacientes); no entra a clinica.db.

@app.route('/api/fotos/agenda-dia', methods=['GET'])
def fotos_agenda_dia():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    try:
        dia = date.fromisoformat(request.args.get('fecha') or '')
    except ValueError:
        return jsonify({'ok': False, 'error': 'fecha invalida (YYYY-MM-DD)'}), 400
    if dia > fechas.hoy_chile():
        return jsonify({'ok': False, 'error': 'fecha futura'}), 400
    cfg = scheduling.load_config()
    if not cfg['dentidesk']['enabled']:
        return jsonify({'ok': False, 'error': 'Modo demo: sin credenciales DentiDesk'}), 400
    import pacientes
    citas = []
    for c in dentidesk._get_agenda_day(cfg, dia, max_age=1800):
        rut = (c.get('PatientDocument') or '').strip()
        reg = pacientes.lookup(rut) or {}
        citas.append({
            'hora': (c.get('time') or '')[:5],
            'duracion': c.get('duration'),
            'doctor': dentidesk.sin_titulo_doctor(c.get('ProfessionalName') or ''),
            'motivo': c.get('Reason') or '',
            'estado': c.get('Status') or '',
            'id_status': c.get('IdStatus'),
            'rut': rut,
            'nombre_agenda': c.get('PatientName') or '',
            'nombres': reg.get('nombres', ''),
            'apellidos': reg.get('apellidos', ''),
            # El "Ficha Nº" que muestra la pantalla de DentiDesk: el observador lo lee en
            # la foto de la ficha cuando el RUT no se alcanza a leer.
            'id_paciente': str(reg.get('id_paciente') or ''),
        })
    return jsonify({'ok': True, 'fecha': dia.isoformat(), 'citas': citas})


@app.route('/api/fotos/aviso', methods=['POST'])
def fotos_aviso():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.json or {}
    tipo = data.get('tipo')
    if tipo not in ('listo', 'detenido'):
        return jsonify({'ok': False, 'error': "tipo debe ser 'listo' o 'detenido'"}), 400
    resumen = data.get('resumen') or {}
    if not isinstance(resumen, dict) or len(resumen) > 30:
        return jsonify({'ok': False, 'error': 'resumen invalido'}), 400
    destino = psq.email_doctor('alberto') or os.getenv('SMTP_USER', '').strip()
    r = notify.avisar_ordenar_fotos(destino, tipo, resumen)
    return jsonify(r), (200 if r.get('ok') else 502)


# ══════════════════════════════════════════════════════════════════════════════
# ESTADO DEL PACIENTE (menu filtrado de la agenda online) ── paciente_estado.py
# ══════════════════════════════════════════════════════════════════════════════
#
# Tres endpoints, TODOS con ADMIN_TOKEN (a diferencia de /api/agenda/paciente,
# que es publico y solo expone estado_categoria/motivos_permitidos filtrados).
# Se ubican junto a CONTROL DENTAL a proposito: mismo molde de barrido/backfill.

@app.route('/api/asistente/paciente-estado', methods=['GET'])
def asistente_paciente_estado_get():
    """F2/panel: el registro completo de un paciente para mostrarlo en el
    panel -- combina get() (ultima_cita/ultimo_motivo/fuente cruda del store)
    con clasificar() (estado ya resuelto + vigencia + motivos_permitidos, que
    es lo mismo que consulta el agendamiento online)."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    rut = request.args.get('rut', '')
    if not scheduling.rut_valido(rut):
        return jsonify({'ok': False, 'error': 'RUT invalido'}), 400
    reg = paciente_estado.get(rut) or {}
    clasif = paciente_estado.clasificar(rut)
    return jsonify({
        'ok': True,
        'estado': clasif.get('estado'),
        'fuente': clasif.get('fuente'),
        'ultima_cita': reg.get('ultima_cita', ''),
        'ultimo_motivo': reg.get('ultimo_motivo', ''),
        'motivos_permitidos': clasif.get('motivos_permitidos'),
    })


@app.route('/api/asistente/paciente-estado', methods=['POST'])
def asistente_paciente_estado_post():
    """F2/panel: override manual del estado clinico (set_manual). estado=''
    limpia el override -- vuelve a que el barrido/reserva online decidan."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.json or {}
    rut = (data.get('rut') or '').strip()
    if not scheduling.rut_valido(rut):
        return jsonify({'ok': False, 'error': 'RUT invalido'}), 400
    estado = (data.get('estado') or '').strip()
    if estado and estado not in paciente_estado._ESTADOS_VALIDOS:
        return jsonify({'ok': False,
                        'error': f'estado desconocido: {estado!r} (validos: '
                                 f'{sorted(paciente_estado._ESTADOS_VALIDOS)})'}), 400
    p = paciente_estado.set_manual(rut, estado)
    return jsonify({'ok': True, 'estado': p.get('estado'), 'fuente': p.get('fuente'),
                    'bloqueo_manual': p.get('bloqueo_manual', False)})


@app.route('/api/reagenda-pendientes', methods=['GET'])
def reagenda_pendientes_listar():
    """Los "quiere reagendar" que todavia estan en espera (aun no se decide si
    avisar a recepcion). Util para ver por que un aviso no ha llegado."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import reagenda_pendientes
    pend = reagenda_pendientes.listar()
    # Sin telefono ni RUT: esto se mira y se comenta, y el repo es publico.
    seguro = {ida: {'nombre': p.get('nombre', ''), 'fecha_cita': p.get('fecha_cita', ''),
                    'pedido': p.get('pedido', '')}
              for ida, p in pend.items()}
    return jsonify({'ok': True, 'pendientes': seguro,
                    'minutos_espera': reagenda_pendientes.MINUTOS_ESPERA})


@app.route('/api/reagenda-pendientes/run', methods=['POST'])
def reagenda_pendientes_run():
    """Fuerza el barrido ahora (sin esperar el ciclo de 1 min). Respeta la
    espera de cada pendiente: no adelanta avisos que aun no vencen."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    cfg_dd = scheduling.load_config()
    if not cfg_dd['dentidesk']['enabled']:
        return jsonify({'ok': False, 'error': 'Modo demo: sin credenciales DentiDesk'}), 400
    return jsonify({'ok': True, 'resultado': _procesar_reagenda_pendientes(cfg_dd)})


@app.route('/api/paciente-estado/motivos-desconocidos', methods=['GET'])
def paciente_estado_motivos_desconocidos():
    """Panel: los motivos de DentiDesk que el barrido no supo clasificar, con
    cuantos pacientes dejo 'colgados' cada uno (viendo el menu completo en vez
    del suyo). Es la lista de trabajo para ajustar el sistema a futuro."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    return jsonify({'ok': True, 'motivos': paciente_estado.motivos_desconocidos(),
                    'estados': sorted(paciente_estado.MENU_POR_ESTADO)})


@app.route('/api/paciente-estado/motivo', methods=['POST'])
def paciente_estado_motivo():
    """Panel: decir a que etapa corresponde un motivo. Se guarda en el disco
    persistente (sobrevive a los deploys, a diferencia de la config
    versionada) y reclasifica al tiro a los pacientes que ese motivo tenia
    colgados. categoria='' borra el override."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.json or {}
    reason = (data.get('reason') or '').strip()
    categoria = (data.get('categoria') or '').strip()
    if not reason:
        return jsonify({'ok': False, 'error': 'Falta el motivo'}), 400
    try:
        n = paciente_estado.clasificar_motivo(reason, categoria)
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    return jsonify({'ok': True, 'reclasificados': n})


@app.route('/api/paciente-estado/resumen', methods=['GET'])
def paciente_estado_resumen():
    """Como quedo repartida la cartera tras el barrido (cuantos con fijo, con
    alineadores, dados de alta...). Es la unica forma de saber si el backfill
    poblo la base sin ir paciente por paciente en el F2. Protegido por
    ADMIN_TOKEN aunque no lleve datos personales: dice cuantos pacientes en
    tratamiento tiene la clinica, que es informacion de negocio."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    r = paciente_estado.resumen()
    r['ok'] = True
    return jsonify(r)


@app.route('/api/paciente-estado/backfill', methods=['POST'])
def paciente_estado_backfill():
    """Panel: poblar el store la primera vez (cartera ya en tratamiento).
    Patron EXACTO de /api/control-dental/backfill -- son ~130 llamadas a
    DentiDesk, no pueden correr dentro del request: se lanzan en un hilo
    daemon y se responde de inmediato; el resultado queda en el log."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    cfg_dd = scheduling.load_config()
    if not cfg_dd['dentidesk']['enabled']:
        return jsonify({'ok': False, 'error': 'Modo demo: sin credenciales DentiDesk'}), 400
    data = request.json or {}
    try:
        meses = int(data.get('meses', 6))
    except (TypeError, ValueError):
        meses = 6

    def job():
        try:
            r = paciente_estado.backfill(meses=meses)
            print('[paciente-estado] backfill:', r)
        except Exception as e:
            print('[paciente-estado] error en backfill:', e)
    _threading.Thread(target=job, daemon=True).start()
    return jsonify({'ok': True, 'iniciado': True})


# ══════════════════════════════════════════════════════════════════════════════
# SEGUIMIENTO PRIMERA CONSULTA  (reencantar a quien no avanzo — seguimiento_pc.py)
# ══════════════════════════════════════════════════════════════════════════════
#
# Detecta pacientes que vinieron a su Primera Consulta, fueron atendidos, pero no
# siguieron (sin estudio, sin instalacion, sin hora futura). NO les escribe: los
# expone para que aparezcan en el correo diario del Dr. Alberto (runbook
# revision-evoluciones) con un boton de WhatsApp de texto pre-cargado que EL
# dispara desde su celular. Barrido diario en _loop_seguimiento_pc; el reporte
# lee /pendientes y, tras enviar, confirma con /marcar-mostrados (asi "dos toques"
# no se gastan en corridas que no mandaron correo). Ver seguimiento_pc.py.

@app.route('/api/seguimiento-pc/pendientes', methods=['GET'])
def seguimiento_pc_pendientes():
    """Candidatos a los que les toca un toque en/antes de 'fecha' (query,
    YYYY-MM-DD; default hoy), opcionalmente de un 'doctor' (subcadena del
    profesional de la primera consulta). Cada item trae el mensaje ya armado y
    el numero wa listo. Solo lectura."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    fecha_arg = (request.args.get('fecha') or '').strip()
    try:
        fecha = date.fromisoformat(fecha_arg) if fecha_arg else None
    except ValueError:
        return jsonify({'ok': False, 'error': 'fecha invalida (usar YYYY-MM-DD)'}), 400
    doctor = (request.args.get('doctor') or '').strip() or None
    items = seguimiento_pc.pendientes(fecha=fecha, doctor=doctor)
    return jsonify({'ok': True, 'items': items})


@app.route('/api/seguimiento-pc/marcar-mostrados', methods=['POST'])
def seguimiento_pc_marcar_mostrados():
    """El runbook confirma, tras enviar el correo, que estos RUT ya se mostraron
    -> avanza su toque (1->2, 2->completado). Body {ruts:[...]}."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.get_json(silent=True) or {}
    ruts = data.get('ruts') or []
    if not isinstance(ruts, list):
        return jsonify({'ok': False, 'error': 'ruts debe ser una lista'}), 400
    n = seguimiento_pc.marcar_mostrados(ruts)
    return jsonify({'ok': True, 'avanzados': n})


@app.route('/api/seguimiento-pc/config', methods=['GET'])
def seguimiento_pc_config_get():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    return jsonify({'ok': True, 'config': seguimiento_pc.load_config()})


@app.route('/api/seguimiento-pc/config', methods=['POST'])
def seguimiento_pc_config_post():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    cfg = seguimiento_pc.save_config(request.json or {})
    return jsonify({'ok': True, 'config': cfg})


@app.route('/api/seguimiento-pc/resumen', methods=['GET'])
def seguimiento_pc_resumen():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    return jsonify({'ok': True, 'resumen': seguimiento_pc.resumen(),
                    'candidatos': seguimiento_pc.listar(request.args.get('estado') or None)})


@app.route('/api/seguimiento-pc/no-molestar', methods=['POST'])
def seguimiento_pc_no_molestar():
    """Excluir (o reincluir) a un paciente del seguimiento. Body {rut, quitar?}."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.get_json(silent=True) or {}
    rut = (data.get('rut') or '').strip()
    if not rut:
        return jsonify({'ok': False, 'error': 'Falta el RUT'}), 400
    if data.get('quitar'):
        seguimiento_pc.quitar_no_molestar(rut)
    else:
        seguimiento_pc.agregar_no_molestar(rut)
    return jsonify({'ok': True, 'no_molestar': seguimiento_pc.lista_no_molestar()})


@app.route('/api/seguimiento-pc/descartar', methods=['POST'])
def seguimiento_pc_descartar():
    """El doctor fija el DESENLACE de una primera consulta.
    Body {rut, destino?, motivo?, fecha?, deshacer?}.

    `destino` es uno de seguimiento_pc.DESTINOS:
      no_inicia · en_tratamiento · control_programado · no_requiere
    Sin `destino` se asume 'no_inicia' (era el unico cuando se creo la ruta, y el F2
    y el panel viejo la llaman asi).

    Es distinto de no-molestar: eso solo calla al sistema, esto registra un DESENLACE.
    El panel de KPIs deja de contarlo como 'en curso' al instante (no espera los 90
    dias) y cada destino va en su propio cajon — decidir que no, tener control a 6
    meses y andar con un aparato puesto son tres cosas distintas, y ninguna es fuga."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.get_json(silent=True) or {}
    rut = (data.get('rut') or '').strip()
    if not rut:
        return jsonify({'ok': False, 'error': 'Falta el RUT'}), 400
    if data.get('deshacer'):
        return jsonify({'ok': True, 'deshecho': seguimiento_pc.quitar_destino(rut)})
    destino = (data.get('destino') or 'no_inicia').strip()
    if destino not in seguimiento_pc.DESTINOS:
        return jsonify({'ok': False, 'error': 'destino invalido',
                        'validos': sorted(seguimiento_pc.DESTINOS)}), 400
    mes = (data.get('mes_control') or '').strip()
    # Un mes que vino escrito pero no se entiende se RECHAZA, no se ignora: guardarlo
    # vacío dejaría al doctor creyendo que el sistema va a revisar ese control.
    if mes and destino == 'control_programado' and not seguimiento_pc.mes_valido(mes):
        return jsonify({'ok': False, 'error': 'mes invalido (AAAA-MM)'}), 400
    ok = seguimiento_pc.marcar_destino(rut, destino, motivo=data.get('motivo') or '',
                                       fecha_pc=(data.get('fecha') or '')[:10],
                                       mes_control=mes)
    if not ok:
        return jsonify({'ok': False, 'error': 'RUT invalido'}), 400
    return jsonify({'ok': True, 'destino': destino,
                    'etiqueta': seguimiento_pc.DESTINOS[destino],
                    'mes_control': seguimiento_pc.mes_valido(mes)
                    if destino == 'control_programado' else ''})


@app.route('/api/seguimiento-pc/mes-control', methods=['POST'])
def seguimiento_pc_mes_control():
    """Cambia el mes en que un paciente con 'control programado' debe volver.
    Body {rut, mes: 'AAAA-MM'}. Conserva la nota y la fecha de la marca."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.get_json(silent=True) or {}
    rut = (data.get('rut') or '').strip()
    mes = seguimiento_pc.mes_valido(data.get('mes'))
    if not rut or not mes:
        return jsonify({'ok': False, 'error': 'Falta el RUT o el mes (AAAA-MM)'}), 400
    if not seguimiento_pc.fijar_mes_control(rut, mes):
        return jsonify({'ok': False,
                        'error': 'Ese paciente no esta marcado como control programado'}), 409
    return jsonify({'ok': True, 'mes_control': mes})


@app.route('/api/seguimiento-pc/run', methods=['POST'])
def seguimiento_pc_run():
    """Fuerza el barrido ahora (para probar o poblar la primera vez), sin esperar
    a la ventana del scheduler. Necesita DentiDesk habilitado."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    if not scheduling.load_config()['dentidesk']['enabled']:
        return jsonify({'ok': False, 'error': 'DentiDesk deshabilitado'}), 400
    return jsonify({'ok': True, **seguimiento_pc.barrer()})


# ══════════════════════════════════════════════════════════════════════════════
# REACTIVACION DE INACTIVOS  (reencantar terminados/abandonados — reactivacion.py)
# ══════════════════════════════════════════════════════════════════════════════
#
# Detecta pacientes del Dr. Alberto que terminaron tratamiento hace meses (alta →
# recordar control de retencion) o que abandonaron a mitad (sin hora futura hace
# N meses → invitar a retomar). NO les escribe: los expone en el correo diario con
# boton de WhatsApp de texto pre-cargado (mensaje distinto por poblacion) que el
# dispara desde su celular. Dos toques. Barrido diario en _loop_reactivacion +
# backfill de 18 meses una vez. Ver reactivacion.py.

@app.route('/api/reactivacion/pendientes', methods=['GET'])
def reactivacion_pendientes():
    """Candidatos a reactivar en/antes de 'fecha' (query, YYYY-MM-DD; default
    hoy), opcionalmente de un 'doctor'. Cada item trae poblacion, mensaje ya
    armado y wa_numero. Solo lectura (lo consume el reporte diario)."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    fecha_arg = (request.args.get('fecha') or '').strip()
    try:
        fecha = date.fromisoformat(fecha_arg) if fecha_arg else None
    except ValueError:
        return jsonify({'ok': False, 'error': 'fecha invalida (usar YYYY-MM-DD)'}), 400
    doctor = (request.args.get('doctor') or '').strip() or None
    return jsonify({'ok': True, 'items': reactivacion.pendientes(fecha=fecha, doctor=doctor)})


@app.route('/api/reactivacion/marcar-mostrados', methods=['POST'])
def reactivacion_marcar_mostrados():
    """El runbook confirma, tras enviar el correo, que estos RUT ya se mostraron
    -> avanza su toque. Body {ruts:[...]}."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.get_json(silent=True) or {}
    ruts = data.get('ruts') or []
    if not isinstance(ruts, list):
        return jsonify({'ok': False, 'error': 'ruts debe ser una lista'}), 400
    return jsonify({'ok': True, 'avanzados': reactivacion.marcar_mostrados(ruts)})


@app.route('/api/reactivacion/cerrar', methods=['POST'])
def reactivacion_cerrar():
    """Reparacion: cierra a quienes ya recibieron sus dos toques. Body
    {items:[{rut, fecha}]}, fecha = dia en que se mostro el toque 2."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    items = (request.get_json(silent=True) or {}).get('items')
    if not isinstance(items, list):
        return jsonify({'ok': False, 'error': 'items debe ser una lista'}), 400
    try:
        cerrados = reactivacion.cerrar(items)
    except (KeyError, TypeError, ValueError):
        return jsonify({'ok': False, 'error': 'Cada item lleva rut y fecha (YYYY-MM-DD)'}), 400
    return jsonify({'ok': True, 'cerrados': cerrados})


@app.route('/api/reactivacion/config', methods=['GET'])
def reactivacion_config_get():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    return jsonify({'ok': True, 'config': reactivacion.load_config()})


@app.route('/api/reactivacion/config', methods=['POST'])
def reactivacion_config_post():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    return jsonify({'ok': True, 'config': reactivacion.save_config(request.json or {})})


@app.route('/api/reactivacion/resumen', methods=['GET'])
def reactivacion_resumen():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    return jsonify({'ok': True, 'resumen': reactivacion.resumen(),
                    'candidatos': reactivacion.listar(request.args.get('estado') or None)})


@app.route('/api/reactivacion/no-molestar', methods=['POST'])
def reactivacion_no_molestar():
    """Excluir (o reincluir) a un paciente. Body {rut, quitar?}."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.get_json(silent=True) or {}
    rut = (data.get('rut') or '').strip()
    if not rut:
        return jsonify({'ok': False, 'error': 'Falta el RUT'}), 400
    if data.get('quitar'):
        reactivacion.quitar_no_molestar(rut)
    else:
        reactivacion.agregar_no_molestar(rut)
    return jsonify({'ok': True, 'no_molestar': reactivacion.lista_no_molestar()})


@app.route('/api/reactivacion/run', methods=['POST'])
def reactivacion_run():
    """Fuerza un re-barrido. El barrido profundo (~18 meses) es largo y tiene que
    correr en el LOOP del scheduler (un hilo persistente); lanzarlo desde este
    request no sobrevive en Render/gunicorn. Por eso 'run' solo LIMPIA la marca
    de ultimo barrido -> el loop lo re-ejecuta en su proxima vuelta (~1 min).
    Consultar el avance con GET /api/reactivacion/resumen (campo ultimo_barrido)."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    reactivacion.resetear_barrido()
    return jsonify({'ok': True, 'mensaje': 'Re-barrido encolado; el scheduler lo corre en ~1 min. '
                                           'Ver el avance en /api/reactivacion/resumen (ultimo_barrido).'})


# ══════════════════════════════════════════════════════════════════════════════
# BACKUP / RESPALDO  (punto de restauracion de los datos — modulo backup.py)
# ══════════════════════════════════════════════════════════════════════════════
#
# El codigo ya esta en GitHub; esto respalda los DATOS del disco persistente
# (registros/config gitignoreados + SQLite de compras + firmas) a un .zip en la
# Unidad compartida de Google Drive, reusando la cuenta de servicio de los
# consentimientos. Barrido diario en _loop_backup; rota los ultimos N. Ver backup.py.

@app.route('/api/backup/run', methods=['POST'])
def backup_run():
    """Fuerza un respaldo ahora (para probar o antes de un cambio riesgoso).

    Corre en un hilo aparte y responde al tiro: armar el zip y subirlo a Drive
    puede pasar del tope de 60 s de gunicorn, que mata al worker a mitad del
    respaldo (paso el 2026-10-15). El resultado se ve en /api/backup/estado."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403

    def _correr():
        with memoria.tarea('backup-manual'):
            r = backup.respaldar()
        print('[backup-manual]', {k: r.get(k) for k in ('ok', 'nombre', 'archivos', 'subido', 'error')})
    _threading.Thread(target=_correr, daemon=True, name='backup-manual').start()
    return jsonify({'ok': True, 'en_curso': True,
                    'mensaje': 'Respaldo iniciado; ver /api/backup/estado en un minuto.'}), 202


@app.route('/api/diagnostico/hilos', methods=['GET'])
def diagnostico_hilos():
    """En que linea esta cada hilo del proceso (para un trabajo que se cuelga sin
    error). Solo nombres de archivo, funciones y lineas de codigo: ningun dato."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import sys as _sys
    import traceback as _tb
    nombres = {t.ident: t.name for t in _threading.enumerate()}
    hilos = []
    for ident, frame in _sys._current_frames().items():
        pila = _tb.extract_stack(frame)[-12:]
        hilos.append({'hilo': nombres.get(ident, str(ident)),
                      'pila': [f'{Path(f.filename).name}:{f.lineno} {f.name} | {(f.line or "")[:90]}'
                               for f in pila]})
    return jsonify({'ok': True, 'hilos': hilos})


@app.route('/api/backup/estado', methods=['GET'])
def backup_estado():
    """Ultimo respaldo + historial reciente, para el panel/diagnostico."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    return jsonify({'ok': True, **backup.estado()})


@app.route('/api/respaldos/vigilancia', methods=['GET'])
def respaldos_vigilancia():
    """Cuantos dias lleva cada respaldo (Render y DIGITAL1) sin hacerse. Solo
    consulta: no envia correo ni cambia el contador de avisos."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    return jsonify({'ok': True, 'umbral_dias': vigilante_respaldos.UMBRAL_DIAS,
                    'respaldos': vigilante_respaldos.evaluar()})


@app.route('/api/respaldos/vigilancia/run', methods=['POST'])
def respaldos_vigilancia_run():
    """Fuerza el chequeo ahora (con envio de correo si toca). Respeta la regla de
    no repetir: avisa al cruzar 4 dias y luego cada multiplo (8, 12...)."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    return jsonify(vigilante_respaldos.revisar())


# ══════════════════════════════════════════════════════════════════════════════
# REPORTE SEMANAL  (KPIs de negocio al correo — modulo reporte_semanal.py)
# ══════════════════════════════════════════════════════════════════════════════
#
# Correo semanal (lunes) al Dr. Alberto con 4 areas: Comercial, Clinico,
# Reputacion, Operacion. Agrega lo que ya existe (stats, nps, seguimiento_pc,
# reactivacion, seguros, compras) + un barrido corto (~5 dias) de la agenda para
# contar atendidos/no-shows/inicios/altas. Job autonomo del backend en
# _loop_reporte_semanal (no depende de una sesion de Claude). Ver reporte_semanal.py.

@app.route('/api/reporte/semanal/preview', methods=['GET'])
def reporte_semanal_preview():
    """Arma el reporte de la semana anterior y devuelve el HTML SIN enviarlo (para
    revisarlo). Query opcional desde=&hasta= (YYYY-MM-DD) para otro rango."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    try:
        desde_a = (request.args.get('desde') or '').strip()
        hasta_a = (request.args.get('hasta') or '').strip()
        if desde_a and hasta_a:
            desde, hasta = date.fromisoformat(desde_a), date.fromisoformat(hasta_a)
        else:
            desde, hasta = reporte_semanal.ventana_semana_anterior()
    except ValueError:
        return jsonify({'ok': False, 'error': 'fechas invalidas (YYYY-MM-DD)'}), 400
    kpis = reporte_semanal.agregar(desde, hasta)
    return reporte_semanal.render_html(kpis), 200, {'Content-Type': 'text/html; charset=utf-8'}


@app.route('/api/reporte/semanal/run', methods=['POST'])
def reporte_semanal_run():
    """Arma y ENVIA el reporte de la semana anterior al correo del Dr. Alberto.
    Lo usa el scheduler (lunes) y sirve para un envio de prueba manual."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    desde, hasta = reporte_semanal.ventana_semana_anterior()
    kpis = reporte_semanal.agregar(desde, hasta)
    html = reporte_semanal.render_html(kpis)
    enviado = notify.enviar_reporte_semanal(reporte_semanal.asunto(kpis), html)
    return jsonify({'ok': True, 'enviado': bool(enviado),
                    'desde': desde.isoformat(), 'hasta': hasta.isoformat()})


# ══════════════════════════════════════════════════════════════════════════════
# PANEL DE KPIs  (datamart de la agenda — modulo kpi.py)
# ══════════════════════════════════════════════════════════════════════════════
#
# A diferencia del reporte semanal de arriba (que recalcula todo contra DentiDesk en
# cada corrida y no guarda nada), esto consulta una COPIA LOCAL de la agenda que se
# alimenta sola con _loop_kpi_cosecha. Por eso puede mostrar series de años y comparar
# contra el mismo periodo del año anterior, que es lo que un panel necesita.
# Todas las rutas leen de SQLite: cero red, respuesta inmediata.

# El esquema se crea al arrancar, igual que compras.init_db() unas lineas mas abajo.
# Sin esto las tablas no existen nunca en produccion y CUALQUIER endpoint de KPIs
# responde 500 ("no such table: citas"): en local no se nota porque los scripts de
# backfill y las pruebas llaman a init_db() por su cuenta. Es idempotente.
try:
    kpi.init_db()
except Exception as _e:
    print('[kpi] init_db error:', _e)

# Las tablas clinicas viven en el MISMO archivo que las de kpi (clinica.db): es
# lo que permite que un JOIN cruce un ancho de arcada con el destino de la
# primera consulta sin salir de SQL. Idempotente, igual que la de arriba.
try:
    clinico.init_db()
except Exception as _e:
    print('[clinico] init_db error:', _e)


def _kpi_rango():
    """(desde, hasta, doctor) de los query params. Sin fechas: el mes en curso.
    Devuelve None si alguna fecha viene mal formada."""
    try:
        d = (request.args.get('desde') or '').strip()
        h = (request.args.get('hasta') or '').strip()
        desde = date.fromisoformat(d) if d else None
        hasta = date.fromisoformat(h) if h else None
    except ValueError:
        return None
    return desde, hasta, (request.args.get('doctor') or '').strip()


@app.route('/api/kpi/resumen', methods=['GET'])
def kpi_resumen():
    """Portada del panel: tiles del periodo + mismo periodo del año anterior +
    variacion, mas ocupacion futura, confirmacion vigente y calidad de datos."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    r = _kpi_rango()
    if r is None:
        return jsonify({'ok': False, 'error': 'fechas invalidas (YYYY-MM-DD)'}), 400
    desde, hasta, doctor = r
    return jsonify({'ok': True, 'resumen': kpi.resumen(desde, hasta, doctor or None)})


@app.route('/api/kpi/serie', methods=['GET'])
def kpi_serie():
    """Una fila por mes con todos los conteos (atendidos, no-shows, primeras
    consultas, inicios, altas, horas). El panel elige que graficar."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    r = _kpi_rango()
    if r is None:
        return jsonify({'ok': False, 'error': 'fechas invalidas (YYYY-MM-DD)'}), 400
    desde, hasta, doctor = r
    return jsonify({'ok': True, 'serie': kpi.serie_mensual(desde, hasta, doctor or None)})


@app.route('/api/kpi/primeras-consultas', methods=['GET'])
def kpi_primeras_consultas():
    """El reparto de destinos de cada primera consulta: inicio / siguio / no_inicia /
    perdido / en_ventana. Incluye las listas de PERDIDOS y EN CURSO (con RUT y nombre)
    para poder contactarlos o marcarlos — es la unica ruta de este bloque que devuelve
    datos de paciente."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    r = _kpi_rango()
    if r is None:
        return jsonify({'ok': False, 'error': 'fechas invalidas (YYYY-MM-DD)'}), 400
    desde, hasta, doctor = r
    d = kpi.destino_primeras_consultas(desde, hasta, doctor or None)

    # El datamart guarda el RUT pero NO el nombre (la tabla `citas` no lo tiene), y una
    # lista de RUT pelados no sirve para decidir nada. Se resuelve aca, contra la base
    # local de pacientes, para no meterle esa dependencia a kpi.py.
    def _con_nombre(items):
        import pacientes          # perezoso, como el resto de los usos en este archivo
        for it in items:
            rec = pacientes.lookup(it.get('rut', '')) or {}
            nom = ' '.join(x for x in (rec.get('nombres'), rec.get('apellidos')) if x)
            it['nombre'] = nom.strip()
        return items

    try:
        # Las TRES listas. `reasignables` es la que pinta la tabla del panel: sin
        # nombre quedan RUT pelados y no se puede decidir sobre nadie.
        _con_nombre(d.get('en_curso') or [])
        _con_nombre(d.get('perdidos') or [])
        _con_nombre(d.get('reasignables') or [])
    except Exception as e:
        # Sin nombre la lista igual sirve (queda el RUT): no vale la pena caerse.
        app.logger.warning('kpi: no se pudieron resolver nombres: %s', e)

    # Los controles programados NO dependen del rango de fechas elegido: un paciente al
    # que se le pidió volver en marzo hay que verlo aunque su consulta caiga fuera del
    # período en pantalla. Un fallo acá no puede tumbar el resto de la respuesta.
    try:
        controles = kpi.controles_programados()
        _con_nombre(controles.get('items') or [])
    except Exception as e:
        app.logger.warning('kpi: controles programados: %s', e)
        controles = {'total': 0, 'conteo': {}, 'items': [], 'error': True}
    return jsonify({'ok': True, 'destino': d, 'controles': controles})


@app.route('/api/kpi/ocupacion', methods=['GET'])
def kpi_ocupacion():
    """Capacidad usada. `historica` son horas por dia trabajado (no un %: para un dia
    pasado no existe el denominador real). `futura` si trae % real, desde
    getAvailableHours via la tabla disponibilidad."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    r = _kpi_rango()
    if r is None:
        return jsonify({'ok': False, 'error': 'fechas invalidas (YYYY-MM-DD)'}), 400
    desde, hasta, doctor = r
    return jsonify({'ok': True,
                    'historica': kpi.ocupacion(desde, hasta, doctor or None),
                    'futura': kpi.ocupacion_futura(doctor=doctor or None),
                    'heatmap': kpi.heatmap(desde, hasta, doctor or None)})


@app.route('/api/kpi/fugas', methods=['GET'])
def kpi_fugas():
    """Inasistencia, cancelacion y reagenda + la confirmacion de las citas que aun no
    ocurren (la unica medible: ver la nota en kpi.fugas)."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    r = _kpi_rango()
    if r is None:
        return jsonify({'ok': False, 'error': 'fechas invalidas (YYYY-MM-DD)'}), 400
    desde, hasta, doctor = r
    return jsonify({'ok': True,
                    'fugas': kpi.fugas(desde, hasta, doctor or None),
                    'confirmacion': kpi.tasa_confirmacion_vigente(doctor or None)})


@app.route('/api/kpi/cartera', methods=['GET'])
def kpi_cartera():
    """Inicios vs altas (flujo neto) y tamaño de la cartera activa."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    r = _kpi_rango()
    if r is None:
        return jsonify({'ok': False, 'error': 'fechas invalidas (YYYY-MM-DD)'}), 400
    desde, hasta, doctor = r
    return jsonify({'ok': True,
                    'cartera': kpi.cartera(desde, hasta, doctor or None),
                    'origen': kpi.origen_reservas(desde, hasta, doctor or None)})


@app.route('/api/kpi/calidad', methods=['GET'])
def kpi_calidad():
    """Motivos y estados que el datamart no supo clasificar, y cuantas citas vienen
    SIN motivo desde DentiDesk (~19%). Es la lista de trabajo para afinar los mapas."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    r = _kpi_rango()
    if r is None:
        return jsonify({'ok': False, 'error': 'fechas invalidas (YYYY-MM-DD)'}), 400
    desde, hasta, _ = r
    return jsonify({'ok': True, 'calidad': kpi.calidad_datos(desde, hasta),
                    'cosechas': kpi.snapshot('kpi_cosecha', 14)})


@app.route('/api/kpi/cosechar', methods=['POST'])
def kpi_cosechar():
    """Fuerza la cosecha de la ventana movil (lo que hace el loop una vez al dia).
    Util tras un cambio de datos en DentiDesk que se quiere ver de inmediato."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.get_json(silent=True) or {}
    try:
        atras = max(1, min(int(data.get('dias_atras', 30)), 120))
        adelante = max(1, min(int(data.get('dias_adelante', 45)), 120))
    except (TypeError, ValueError):
        return jsonify({'ok': False, 'error': 'dias invalidos'}), 400
    return jsonify(kpi.cosechar(dias_atras=atras, dias_adelante=adelante))


@app.route('/api/kpi/backfill', methods=['POST'])
def kpi_backfill():
    """Reconstruye la historia barriendo getAgendaDay hacia atras. Se corre UNA vez y
    FUERA DE HORARIO: son miles de requests contra la app que la clinica esta usando.
    Corre en un hilo (como control-dental/backfill) para no colgar el request."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.get_json(silent=True) or {}
    try:
        desde = date.fromisoformat(data['desde'])
        hasta = date.fromisoformat(data['hasta']) if data.get('hasta') else fechas.hoy_chile()
    except (KeyError, TypeError, ValueError):
        return jsonify({'ok': False, 'error': 'falta desde (YYYY-MM-DD)'}), 400
    if desde > hasta:
        return jsonify({'ok': False, 'error': 'desde es posterior a hasta'}), 400

    def job():
        try:
            r = kpi.backfill(desde, hasta)
            print('[kpi] backfill terminado:', r)
        except Exception as e:
            print('[kpi] backfill error:', e)

    _threading.Thread(target=job, daemon=True).start()
    return jsonify({'ok': True, 'lanzado': True, 'desde': desde.isoformat(),
                    'hasta': hasta.isoformat(),
                    'nota': 'corre en segundo plano; ver progreso en /api/kpi/calidad'})


@app.route('/api/kpi/ingresos', methods=['POST'])
def kpi_ingresos():
    """Recibe las boletas/facturas DTE que la extension F2 lee con la SESION del
    navegador (DentiDesk no las expone por API y su login tiene reCAPTCHA, asi que no
    hay forma de leerlas server-side). Body: {dtes:[...]} con las filas tal cual las
    devuelve ajaxConfigIntegracionSii. Upsert por folio: es idempotente, la extension
    puede reenviar el mismo mes las veces que quiera."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.get_json(silent=True) or {}
    dtes = data.get('dtes')
    if not isinstance(dtes, list):
        return jsonify({'ok': False, 'error': 'falta dtes (lista)'}), 400
    if len(dtes) > 5000:
        return jsonify({'ok': False, 'error': 'demasiadas filas en un envio'}), 400
    return jsonify(kpi.registrar_ingresos(dtes))


@app.route('/api/kpi/plata', methods=['GET'])
def kpi_plata():
    """Ingresos (boletas DTE), gastos (compras.py) y margen, mas el ingreso por hora de
    sillon. Devuelve meses_con_ingresos para que el panel no dibuje un margen falso
    cuando todavia no se han cargado boletas del periodo."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    r = _kpi_rango()
    if r is None:
        return jsonify({'ok': False, 'error': 'fechas invalidas (YYYY-MM-DD)'}), 400
    desde, hasta, doctor = r
    return jsonify({'ok': True, 'plata': kpi.plata(desde, hasta, doctor or None)})


@app.route('/api/kpi/reclasificar', methods=['POST'])
def kpi_reclasificar():
    """Recalcula categoria/estado/doctor desde los campos crudos ya guardados. Se usa
    despues de agregar un motivo o estado nuevo a los mapas de kpi.py: evita tener que
    volver a barrer años de agenda. Cero red."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    return jsonify(kpi.reclasificar(scheduling.load_config()))


# ══════════════════════════════════════════════════════════════════════════════
# BASE CLINICA / INVESTIGACION  (modulo clinico.py)
# ══════════════════════════════════════════════════════════════════════════════
#
# La proyeccion del registro clinico y del resto de los sistemas sobre la misma
# base que la agenda, para poder cruzar cualquier dato con cualquier otro.
#
# Todo lo que sirven estas rutas es DERIVADO: la fuente de verdad sigue siendo
# el JSON de cada modulo. Por eso `proyectar` se puede correr las veces que sea.

def _clinico_filtros():
    """Los filtros del contador de muestra, desde la query string.

    Las clases vienen como lista repetida o separadas por coma
    (?clase_molar=I&clase_molar=II  o  ?clase_molar=I,II).
    """
    def _lista(nombre):
        crudo = request.args.getlist(nombre) or []
        vals = []
        for c in crudo:
            vals += [x.strip().upper() for x in c.split(',') if x.strip()]
        return [v for v in vals if v in clinico.CLASES]

    def _num(nombre):
        v = (request.args.get(nombre) or '').strip()
        if not v:
            return None
        try:
            return float(v)
        except ValueError:
            return None

    trat = (request.args.get('tratamiento_previo') or 'todos').strip()
    return {
        'tratamiento_previo': trat if trat in clinico.TRAT_PREVIO else 'todos',
        'clase_molar': _lista('clase_molar'),
        'clase_canina': _lista('clase_canina'),
        'lados': 'alguno' if (request.args.get('lados') == 'alguno') else 'ambos',
        'sexo': (request.args.get('sexo') or '').strip().upper()[:1],
        'edad_min': _num('edad_min'),
        'edad_max': _num('edad_max'),
        'medida': (request.args.get('medida') or '').strip(),
        'arcada': (request.args.get('arcada') or '').strip(),
        'solo_sexo_confirmado': request.args.get('solo_sexo_confirmado') == '1',
        'solo_con_medidor': request.args.get('solo_con_medidor') == '1',
    }


@app.route('/api/clinico/estado', methods=['GET'])
def clinico_estado():
    """Que hay proyectado, cuando fue la ultima vez y que limita los datos."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    # Reproyecta solo si el registro cambio, para que el panel muestre al
    # paciente de hoy. No se hace al guardar el informe: ahi no puede haber una
    # escritura a SQLite de por medio.
    try:
        clinico.proyectar_si_hace_falta()
    except Exception as e:
        log.warning('[clinico] proyeccion al vuelo fallo: %r', e)
    return jsonify({'ok': True, 'estado': clinico.estado()})


@app.route('/api/clinico/proyectar', methods=['POST'])
def clinico_proyectar():
    """Reconstruye las tablas clinicas desde los JSON. Cero red, idempotente."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    try:
        return jsonify(clinico.proyectar_todo())
    except Exception as e:
        log.warning('[clinico] proyectar fallo: %r', e)
        return jsonify({'ok': False, 'error': str(e)}), 500


@app.route('/api/clinico/muestra', methods=['GET'])
def clinico_muestra():
    """El contador de muestra para la normativa propia de anchos de arcada."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    try:
        clinico.proyectar_si_hace_falta()
    except Exception as e:
        log.warning('[clinico] proyeccion al vuelo fallo: %r', e)
    return jsonify({'ok': True, 'muestra': clinico.muestra(_clinico_filtros())})


# ── BUSCADOR DE CASOS (casos.py) ──────────────────────────────────────────────
# Tratamientos armados desde la agenda: buscar por doctor, aparato, edad al
# inicio, fase. Devuelven RUT y nombre -> ADMIN_TOKEN (regla 4).

def _casos_filtros():
    a = request.args
    def _ent(k):
        v = (a.get(k) or '').strip()
        return int(v) if v.isdigit() else None
    return {
        'doctor': (a.get('doctor') or '').strip(),
        'familias': [x for x in (a.get('familias') or '').split(',') if x],
        'tipo': (a.get('tipo') or '').strip(),
        'fase': (a.get('fase') or '').strip(),
        'estado': (a.get('estado') or '').strip(),
        'sexo': (a.get('sexo') or '').strip().upper()[:1],
        'edad_min': _ent('edad_min'),
        'edad_max': _ent('edad_max'),
        'desde': (a.get('desde') or '').strip()[:10],
        'hasta': (a.get('hasta') or '').strip()[:10],
        'solo_confiables': a.get('solo_confiables') == '1',
        'solo_terminados': a.get('solo_terminados') == '1',
        'esqueletal': (a.get('esqueletal') or '').strip().upper(),
        'biotipo': (a.get('biotipo') or '').strip().lower(),
        'clase_molar': (a.get('clase_molar') or '').strip().upper(),
        'clase_canina': (a.get('clase_canina') or '').strip().upper(),
        'lados': 'alguno' if a.get('lados') == 'alguno' else 'ambos',
        'con_estudio': a.get('con_estudio') == '1',
        'texto': (a.get('texto') or '').strip()[:120],
    }


@app.route('/api/casos/buscar', methods=['GET'])
def casos_buscar():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import casos
    try:
        offset = max(0, int(request.args.get('offset') or 0))
    except ValueError:
        offset = 0
    try:
        return jsonify(casos.buscar(_casos_filtros(), limite=50, offset=offset))
    except Exception as e:
        log.warning('[casos] buscar fallo: %r', e)
        return jsonify({'ok': False, 'error': str(e)}), 500


@app.route('/api/casos/paciente', methods=['GET'])
def casos_paciente():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import casos
    return jsonify(casos.linea_tiempo(request.args.get('rut') or ''))


@app.route('/api/casos/motivos-sin-clasificar', methods=['GET'])
def casos_motivos_sin_clasificar():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import casos
    return jsonify({'ok': True, 'motivos': casos.motivos_sin_clasificar()})


# ── ESTUDIOS DE ORTODONCIA (estudios.py) ──────────────────────────────────────
# La extension F2 lee la ficha de Ortodoncia de DentiDesk con la sesion del
# navegador (el login tiene captcha) y la manda aca. Dato clinico -> ADMIN_TOKEN.

@app.route('/api/estudios/pendientes', methods=['GET'])
def estudios_pendientes():
    """Que pacientes leer ahora. {pendientes: [{rut, id_paciente, id_ficha_medica}]}"""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import estudios
    try:
        limite = int(request.args.get('limite') or 25)
    except ValueError:
        limite = 25
    return jsonify({'ok': True, **estudios.pendientes(limite)})


@app.route('/api/estudios/lote', methods=['POST'])
def estudios_lote():
    """{pacientes: [{rut, id_paciente, id_ficha_medica, estudios: [campos]}]}"""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import estudios
    lote = (request.json or {}).get('pacientes')
    if not isinstance(lote, list):
        return jsonify({'ok': False, 'error': 'falta pacientes'}), 400
    try:
        return jsonify({'ok': True, **estudios.recibir_lote(lote)})
    except Exception as e:
        log.warning('[estudios] lote fallo: %r', e)
        return jsonify({'ok': False, 'error': 'no se pudo guardar el lote'}), 500


@app.route('/api/estudios/estado', methods=['GET'])
def estudios_estado():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import estudios
    st = estudios.estado()
    try:
        st['faltan'] = estudios.pendientes(1)['faltan']
    except Exception as e:
        log.warning('[estudios] pendientes fallo: %r', e)
    return jsonify({'ok': True, **st})


@app.route('/api/clinico/export.csv', methods=['GET'])
def clinico_export():
    """Las mediciones en filas planas, para analizarlas fuera.

    ⚠️ El archivo LLEVA RUT y no existe un modo "anonimo" a proposito: cambiar
    el RUT por un hash dejaria igual la fecha, la edad, la comuna y el sexo, y
    en una clinica de 4.000 pacientes esa combinacion identifica a una persona.
    Un boton rotulado "anonimo" que no lo es invita a mandar el archivo por
    correo. Anonimizar de verdad (agregar, o re-etiquetar sin guardar el mapeo)
    es un trabajo propio, para cuando haya un estudio concreto.
    """
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import csv
    import io as _io
    try:
        clinico.proyectar_si_hace_falta()
    except Exception as e:
        log.warning('[clinico] proyeccion al vuelo fallo: %r', e)
    filas = clinico.filas_export(_clinico_filtros())
    buf = _io.StringIO()
    campos = list(filas[0].keys()) if filas else ['rut', 'fecha', 'clave', 'valor_mm']
    w = csv.DictWriter(buf, fieldnames=campos, extrasaction='ignore')
    w.writeheader()
    w.writerows(filas)
    return app.response_class(
        buf.getvalue(), mimetype='text/csv; charset=utf-8',
        headers={'Content-Disposition':
                 'attachment; filename="mediciones-%s.csv"' % fechas.hoy_chile()})


# ══════════════════════════════════════════════════════════════════════════════
# PERFIL DE PACIENTES  (perfil.py + referidos.py + geocodificar.py)
# ══════════════════════════════════════════════════════════════════════════════
#
# Quien llega, quien inicia, de donde viene y quien lo trajo. Todo AGREGADO salvo
# el ranking de recomendadores. Todas con ADMIN_TOKEN (regla 4): ninguna es publica.

def _perfil_listo():
    """Reproyecta si el registro de informes cambio (mismo criterio que
    /api/clinico/estado). El perfil se reproyecta entero cada noche; esto solo
    evita mostrar una base a medio armar el primer dia."""
    try:
        con = basedatos.conectar()
        try:
            n = con.execute('SELECT COUNT(*) FROM fichas_perfil').fetchone()[0]
        finally:
            con.close()
        if not n:
            clinico.proyectar_todo()
    except Exception as e:
        log.warning('[perfil] proyeccion al vuelo fallo: %r', e)


@app.route('/api/perfil/resumen', methods=['GET'])
def perfil_resumen():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import perfil
    _perfil_listo()
    dim = (request.args.get('dim') or 'canal').strip()
    if dim not in perfil.DIMENSIONES:
        dim = 'canal'
    try:
        return jsonify({'ok': True, **perfil.resumen(
            desde=request.args.get('desde') or None,
            hasta=request.args.get('hasta') or None, dim_inicio=dim,
            doctor=(request.args.get('doctor') or '').strip()[:30],
            estado=(request.args.get('estado') or '').strip()[:30])})
    except Exception as e:
        log.warning('[perfil] resumen fallo: %r', e)
        return jsonify({'ok': False, 'error': str(e)}), 500


@app.route('/api/perfil/mapa', methods=['GET'])
def perfil_mapa():
    """Celdas de ~100 m con cuantos pacientes viven ahi. Sin RUT."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import perfil
    filtro = {k: (request.args.get(k) or '').strip()
              for k in ('universo', 'destino', 'canal', 'banda_edad', 'aproximadas',
                        'estado', 'doctor', 'doctor_pc')}
    return jsonify({'ok': True, **perfil.mapa(filtro)})


@app.route('/api/perfil/comunas.geojson', methods=['GET'])
def perfil_comunas_geojson():
    """Limites de las comunas de la RM (datos publicos de OpenStreetMap)."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import perfil
    return jsonify(perfil.comunas_geojson())


@app.route('/api/perfil/referidos/por-confirmar', methods=['GET'])
def perfil_referidos_pendientes():
    """Respuestas a "¿quien le recomendo?" que el sistema no supo leer."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import fichas
    import pacientes
    import referidos
    perf = fichas.perfiles()
    clasif, _ctx = referidos.clasificar_todas(perf, pacientes._load_index())
    cfg = referidos.config()
    return jsonify({'ok': True, 'pendientes': referidos.por_confirmar(perf, clasif),
                    'confirmados': [{'norm': k, **v} for k, v in
                                    sorted(cfg['confirmados'].items())],
                    'alias': cfg['alias'], 'canales': referidos.ETIQUETAS})


@app.route('/api/perfil/referidos/confirmar', methods=['POST'])
def perfil_referidos_confirmar():
    """Ensena al sistema como leer un texto. body: {texto, canal, nombre?, rut?,
    olvidar?} o {alias_origen, alias_destino}."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import referidos
    d = request.json or {}
    try:
        if d.get('alias_origen'):
            referidos.fijar_alias(d['alias_origen'], d.get('alias_destino') or '')
        elif d.get('olvidar'):
            referidos.olvidar(d.get('texto') or '')
        else:
            referidos.confirmar(d.get('texto') or '', (d.get('canal') or '').strip(),
                                nombre=d.get('nombre') or '', rut=d.get('rut') or '')
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    # Se reproyecta al tiro: si no, el panel sigue mostrando el texto como
    # pendiente hasta la noche y parece que el boton no hizo nada.
    try:
        clinico.proyectar_todo()
    except Exception as e:
        log.warning('[perfil] reproyeccion tras confirmar fallo: %r', e)
    return jsonify({'ok': True})


@app.route('/api/perfil/geocodificar/run', methods=['POST'])
def perfil_geocodificar_run():
    """Geocodifica un lote de direcciones nuevas en segundo plano (1 por segundo,
    politica de Nominatim). Responde al tiro."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import threading
    import geocodificar
    if geocodificar.en_curso():
        return jsonify({'ok': True, 'mensaje': 'Ya se están ubicando direcciones; '
                        'el avance aparece abajo.'})
    maximo = min(int((request.json or {}).get('maximo') or 300), 1500)

    def _correr():
        r = geocodificar.correr(maximo=maximo)
        print('[geocodificar] manual', r)
        try:
            clinico.proyectar_todo()
        except Exception as e:
            print('[geocodificar] reproyeccion fallo:', e)
    threading.Thread(target=_correr, daemon=True).start()
    return jsonify({'ok': True, 'mensaje': 'Geocodificando hasta %d direcciones '
                    '(~%d min). Vuelve a cargar despues.' % (maximo, maximo // 55 + 1)})


@app.route('/api/perfil/estado', methods=['GET'])
def perfil_estado():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import fichas
    import geocodificar
    return jsonify({'ok': True, 'geocodificacion': geocodificar.estado(),
                    'fichas': fichas.estado()})


# ══════════════════════════════════════════════════════════════════════════════
# CUMPLEANOS  (equipo + pacientes — modulo cumpleanos.py)
# ══════════════════════════════════════════════════════════════════════════════
#
# Alimenta la seccion de cumpleanos del reporte diario que recibe el Dr. Alberto
# (revision-evoluciones/INSTRUCCIONES.md, Paso 4.8). Dos fuentes: la lista propia
# del equipo (doctores + staff) y la fecha_nacimiento de la base de pacientes,
# sembrada desde el export "Listado de Cumpleanos" de DentiDesk.
#
# Es SOLO LECTURA e informativo: el sistema no saluda a nadie, el saludo lo
# decide y lo manda una persona.

@app.route('/api/cumpleanos/proximos', methods=['GET'])
def cumpleanos_proximos():
    """Cumpleanos de una fecha (query 'fecha' YYYY-MM-DD; default MANANA).

    Devuelve {ok, fecha, fecha_legible, equipo:[{nombre, edad, ...}],
    pacientes:[{rut, nombre, edad, id_paciente, telefono, ...}]}, donde 'edad'
    son los anios que la persona CUMPLE ese dia."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import cumpleanos as _cumple
    from datetime import date as _date
    fecha_arg = (request.args.get('fecha') or '').strip()
    try:
        fecha = _date.fromisoformat(fecha_arg) if fecha_arg else None
    except ValueError:
        return jsonify({'ok': False, 'error': 'fecha invalida (usar YYYY-MM-DD)'}), 400
    return jsonify({'ok': True, **_cumple.proximos(fecha)})


@app.route('/api/cumpleanos/equipo', methods=['GET'])
def cumpleanos_equipo_listar():
    """Lista del equipo con su fecha de nacimiento (para revisar/editar)."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import cumpleanos as _cumple
    lista = _cumple.equipo()
    return jsonify({'ok': True, 'equipo': lista, 'total': len(lista),
                    'pendientes': [p['nombre'] for p in lista if p.get('pendiente')]})


@app.route('/api/cumpleanos/equipo/importar', methods=['POST'])
def cumpleanos_equipo_importar():
    """Carga la lista del equipo desde el texto de la tabla
    ('cumpleanos doctores.txt'), body {texto, reemplazar?}.

    El archivo NO viaja por git a proposito: este repo es PUBLICO (sirve el
    sitio por GitHub Pages) y son fechas de nacimiento de personas reales. Por
    eso la lista se carga por aca y vive en el disco persistente."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import cumpleanos as _cumple
    data = request.get_json(silent=True) or {}
    texto = data.get('texto') or ''
    if not texto.strip():
        return jsonify({'ok': False, 'error': 'Falta el texto de la tabla'}), 400
    res = _cumple.importar_equipo(texto, reemplazar=bool(data.get('reemplazar', True)))
    if not res['total']:
        return jsonify({'ok': False, 'error': 'No se reconocio ninguna fila en la tabla'}), 400
    return jsonify({'ok': True, **res})


# ══════════════════════════════════════════════════════════════════════════════
# NPS / SATISFACCION  (encuesta de satisfaccion por WhatsApp — modulo nps.py)
# ══════════════════════════════════════════════════════════════════════════════
#
# Barrido de citas ATENDIDAS (ayer y hoy) que, unas horas despues de terminada
# la atencion y dentro de una ventana horaria configurable, manda por WhatsApp
# la encuesta de satisfaccion (plantilla notify.enviar_nps). Mismo espiritu que
# CONTROL DENTAL (barrido automatico) pero con las guardas de recaptacion.py
# (no_molestar, cooldown, frecuencia periodica) y anti-oleada al encenderse.

@app.route('/api/nps/config', methods=['GET'])
def nps_config_get():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    return jsonify({'ok': True, 'config': nps.load_config()})


@app.route('/api/nps/config', methods=['POST'])
def nps_config_post():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    cfg = nps.save_config(request.json or {})
    return jsonify({'ok': True, 'config': cfg})


@app.route('/api/nps/resumen', methods=['GET'])
def nps_resumen():
    """Panel: metricas (volumen, tasa de respuesta, NPS, resenas vs baseline,
    mediana de dias envio->respuesta). Forma exacta: ver nps.resumen()."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    return jsonify({'ok': True, 'resumen': nps.resumen()})


@app.route('/api/nps/pacientes', methods=['GET'])
def nps_pacientes():
    """Panel: respuestas filtradas por categoria (promotor|pasivo|detractor)."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    return jsonify({'ok': True, 'items': nps.lista_por_categoria(request.args.get('categoria', ''))})


@app.route('/api/nps/historial', methods=['GET'])
def nps_historial():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    try:
        limite = int(request.args.get('limite', 100))
    except (TypeError, ValueError):
        limite = 100
    return jsonify({'ok': True, 'items': nps.historial(limite)})


@app.route('/api/nps/run', methods=['POST'])
def nps_run():
    """Corre a mano el barrido + envio (prueba manual) -- respeta el registro
    (no reenvia lo ya visto/enviado/bloqueado) pero NO exige cfg['activo'],
    a diferencia del loop automatico."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    ahora = fechas.ahora_chile_aware()
    r = _procesar_nps(nps.load_config(), scheduling.load_config(), ahora)
    return jsonify({'ok': True, 'resultado': r})


@app.route('/api/nps/no-molestar', methods=['POST'])
def nps_no_molestar():
    """F2/panel: boton 'No volver a preguntar' (y su reverso)."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.json or {}
    rut = (data.get('rut') or '').strip()
    if not rut:
        return jsonify({'ok': False, 'error': 'Falta el RUT'}), 400
    if data.get('quitar'):
        lista = nps.quitar_no_molestar(rut)
    else:
        lista = nps.agregar_no_molestar(rut)
    return jsonify({'ok': True, 'no_molestar': lista})


@app.route('/api/nps/metrica-mensual', methods=['POST'])
def nps_metrica_mensual():
    """Panel: carga manual de resenas de Google de un mes (no hay API de
    Google Reviews en este proyecto)."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.json or {}
    mes = (data.get('mes') or '').strip()
    if not mes:
        return jsonify({'ok': False, 'error': 'Falta el mes (YYYY-MM)'}), 400
    nps.set_metrica_mensual(mes, data.get('resenas'), data.get('rating'))
    return jsonify({'ok': True})


@app.route('/api/nps/baseline', methods=['POST'])
def nps_baseline():
    """Panel: guarda el promedio historico (antes de automatizar) para medir
    el impacto real del sistema mas adelante."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.json or {}
    nps.set_baseline(data.get('resenas_mensuales_prom'), data.get('rating'), data.get('meses'))
    return jsonify({'ok': True})


# ══════════════════════════════════════════════════════════════════════════════
# COMPRAS / GASTOS / STOCK  (módulo autónomo, funciona en producción — Render)
# ══════════════════════════════════════════════════════════════════════════════
#
# App online multi-usuario (login propio, roles admin/registro/lectura). Sirve su
# propio frontend en /compras y su API en /api/compras/*. Datos en SQLite en el
# disco persistente (compras.py). NO usa ADMIN_TOKEN (ese protege la parte del
# sitio/agenda); acá la sesión es por usuario, header X-Compras-Token.

import compras as _compras
import pedidos as _pedidos   # del chat a un pedido listo, sobre la misma base

try:
    _compras.init_db()
    # Semilla opcional del primer admin desde env (para Render, sin llamar /setup).
    if _compras.contar_usuarios() == 0:
        _se, _sp = os.environ.get('COMPRAS_SEED_EMAIL'), os.environ.get('COMPRAS_SEED_PASSWORD')
        if _se and _sp:
            _compras.crear_usuario(_se, os.environ.get('COMPRAS_SEED_NOMBRE', 'Administrador'),
                                   _sp, rol='admin')
            print('[compras] primer usuario admin sembrado desde env')
except Exception as _e:
    print('[compras] init_db error:', _e)

def _compras_user():
    """Usuario dueño del X-Compras-Token, o None."""
    tok = request.headers.get('X-Compras-Token') or ''
    return _compras.usuario_por_sesion(tok)


def _require_compras(cap):
    """Devuelve (usuario, None) si el usuario tiene la CAPACIDAD 'cap', o
    (None, respuesta_error) si no. Ver compras.CAPS para el mapa rol→capacidades."""
    u = _compras_user()
    if not u:
        return None, (jsonify({'ok': False, 'error': 'No autenticado'}), 401)
    if cap not in _compras.caps_de(u):
        return None, (jsonify({'ok': False, 'error': 'Sin permiso para esta acción'}), 403)
    return u, None


def _print_autorizado():
    """El agente de impresión se autentica con X-Print-Token (env PRINT_TOKEN) o
    con una sesión admin. Sin PRINT_TOKEN configurado (local) se permite."""
    # Sin PRINT_TOKEN: en local pasa; en Render NO (la cola quedaba abierta a
    # cualquiera -- auditoria 2026-11-10). Una sesion admin de Compras siempre sirve.
    if os.environ.get('PRINT_TOKEN') or not EN_RENDER:
        if secretos.token_ok('PRINT_TOKEN', request.headers.get('X-Print-Token')):
            return True
    u = _compras_user()
    return bool(u and u['rol'] == 'admin')


# ── Frontend + assets (disponibles también en producción) ─────────────────────

@app.route('/compras')
def compras_app():
    return send_from_directory('.', 'compras.html')

@app.route('/compras.js')
def compras_js():
    return send_from_directory('.', 'compras.js')


# ── Autenticación ──────────────────────────────────────────────────────────────

@app.route('/api/compras/setup', methods=['POST'])
@rate_limit("10 per hour")
def compras_setup():
    """Crea el PRIMER usuario admin. Solo funciona si no hay ningún usuario todavía."""
    if _compras.contar_usuarios() > 0:
        return jsonify({'ok': False, 'error': 'El sistema ya está configurado'}), 409
    d = request.json or {}
    try:
        uid = _compras.crear_usuario(d.get('email', ''), d.get('nombre', ''),
                                     d.get('password', ''), rol='admin')
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    token = _compras.crear_sesion(uid)
    return jsonify({'ok': True, 'token': token, 'usuario': _con_caps(
        {'id': uid, 'email': d.get('email'), 'nombre': d.get('nombre'), 'rol': 'admin'})})

def _con_caps(u):
    """Adjunta al usuario sus capacidades (para que el frontend sepa qué mostrar) +
    el contador de pendientes por comprar (badge de solicitudes)."""
    caps = _compras.caps_de(u)
    try:
        n_tareas = len(_tareas.bolsa(u)['bolsa']) if u.get('puesto') else 0
    except Exception:
        n_tareas = 0
    return {**u, 'caps': sorted(caps), 'tareas_disponibles': n_tareas,
            'pendientes': _compras.contar_pendientes(),
            # Facturas esperando sus productos (badge de la pestaña «Por detallar»),
            # contadas con el MISMO filtro que ve esta persona.
            'por_detallar': (_compras.contar_por_detallar(solo_ambito=_ambito_de(u))
                             if 'registrar' in caps else 0),
            # Gastos fijos de meses ya terminados que siguen sin anotar (badge de la
            # pestaña «Gastos fijos»). Solo para administradores: es lo que se paga en
            # sueldos, arriendo, impuestos.
            'gastos_fijos_atrasados': (len(_compras.obligatorios_atrasados())
                                       if 'admin' in caps else 0)}


def _destino_oculto(u, categoria_id=None, proveedor_id=None):
    """Mensaje de error si el rol con `solo_operacion` intenta anotar un gasto en una
    categoría de administración o a un proveedor confidencial; None si puede. Después no
    lo vería, pero igual quedaría un pago en «Sueldos» que nadie pidió."""
    amb = _ambito_de(u)
    if not amb:
        return None
    if _compras.proveedor_confidencial(proveedor_id):
        return 'Proveedor no válido'
    if categoria_id:
        try:
            cat = int(categoria_id)
        except (TypeError, ValueError):
            return 'Categoría no válida'
        if cat not in {c['id'] for c in _compras.listar_categorias(solo_ambito=amb)}:
            return 'Categoría no válida'
    return None


def _compra_abrible(u, cid):
    """La compra si este usuario la puede abrir, o None. Una factura que espera sus
    productos se abre siempre (la necesita «Por detallar»). Las demás piden 'historial',
    y el rol Inventario solo abre las de su ventana de meses: abrir una más antigua por
    su número sería tener el Historial completo por la puerta de atrás."""
    c = _compras.obtener_compra(cid, solo_ambito=_ambito_de(u))
    if not c:
        return None
    if c.get('detalle_estado') == 'pendiente':
        return c          # «Por detallar» la necesita, sea de la fecha que sea
    if not _compras.tiene_cap(u['rol'], 'historial'):
        return None
    # Inventario no abre por su número una compra anterior a lo que su Historial muestra.
    if _ambito_de(u) and (c.get('fecha') or '') < _compras.historial_desde_minimo():
        return None
    return c


def _ambito_de(u):
    """'operacion' si el rol solo puede ver gastos operativos (inventario), o None
    si puede verlo todo. Se aplica en el SERVIDOR, no solo escondiendo botones."""
    return 'operacion' if (u and _compras.tiene_cap(u['rol'], 'solo_operacion')) else None

@app.route('/api/compras/login', methods=['POST'])
@rate_limit("30 per hour")
def compras_login():
    d = request.json or {}
    u = _compras.verificar_login(d.get('email', ''), d.get('password', ''))
    if not u:
        return jsonify({'ok': False, 'error': 'Email o contraseña incorrectos'}), 401
    token = _compras.crear_sesion(u['id'])
    return jsonify({'ok': True, 'token': token, 'usuario': _con_caps(u)})

@app.route('/api/compras/logout', methods=['POST'])
def compras_logout():
    _compras.cerrar_sesion(request.headers.get('X-Compras-Token') or '')
    return jsonify({'ok': True})

@app.route('/api/compras/me', methods=['GET'])
def compras_me():
    u = _compras_user()
    if not u:
        return jsonify({'ok': False, 'configurado': _compras.contar_usuarios() > 0}), 401
    return jsonify({'ok': True, 'usuario': _con_caps(u)})


# ── QR para pedir insumos (admin) ──────────────────────────────────────────────
# El QR abre /compras#qr=<token>: va después del # para que no llegue a los registros del
# servidor. Es una sesión que solo puede pedir (compras.usuario_por_sesion lo exige).

@app.route('/api/compras/qr-pedir', methods=['GET', 'POST'])
def compras_qr_pedir():
    """GET: áreas con su QR. POST {nombre} crea un área · {id} le da un QR nuevo y anula el
    anterior."""
    _, err = _require_compras('admin')
    if err:
        return err
    if request.method == 'POST':
        d = request.json or {}
        try:
            if d.get('id'):
                _compras.renovar_qr(int(d['id']))
            else:
                _compras.crear_area_qr(d.get('nombre'))
        except (ValueError, TypeError) as e:
            return jsonify({'ok': False, 'error': str(e)}), 400
    import segno
    areas = [{'id': a['id'], 'nombre': a['nombre'],
              'qr': a['token'] and segno.make(f"{_pedidos.URL_SITIO}#qr={a['token']}", error='m')
              .svg_data_uri(scale=8, border=2)} for a in _compras.listar_qr_pedir()]
    resp = jsonify({'ok': True, 'areas': areas})
    resp.headers['Cache-Control'] = 'no-store'
    return resp


# ── Usuarios (admin) ───────────────────────────────────────────────────────────

@app.route('/api/compras/usuarios', methods=['GET'])
def compras_usuarios():
    _, err = _require_compras('admin')
    if err:
        return err
    return jsonify({'ok': True, 'usuarios': _compras.listar_usuarios()})

@app.route('/api/compras/usuarios', methods=['POST'])
def compras_usuarios_crear():
    _, err = _require_compras('admin')
    if err:
        return err
    d = request.json or {}
    try:
        uid = _compras.crear_usuario(d.get('email', ''), d.get('nombre', ''),
                                     d.get('password', ''), rol=d.get('rol', 'registro'),
                                     puesto=d.get('puesto', ''),
                                     rol_tareas=d.get('rol_tareas', ''))
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    return jsonify({'ok': True, 'id': uid})

@app.route('/api/compras/usuarios/actualizar', methods=['POST'])
def compras_usuarios_actualizar():
    """Editar usuario. Mandar 'password' = RESTABLECER la clave (para cuando alguien
    la olvida): la cambia y cierra las sesiones abiertas de esa persona."""
    _, err = _require_compras('admin')
    if err:
        return err
    d = request.json or {}
    try:
        _compras.actualizar_usuario(d.get('id'), nombre=d.get('nombre'), rol=d.get('rol'),
                                    activo=d.get('activo'), password=d.get('password') or None,
                                    email=d.get('email') or None, puesto=d.get('puesto'),
                                    rol_tareas=d.get('rol_tareas'))
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    return jsonify({'ok': True})

@app.route('/api/compras/usuarios/eliminar', methods=['POST'])
def compras_usuarios_eliminar():
    """Borra un usuario (no a sí mismo, ni al último admin activo). El historial que
    creó se conserva, solo se desvincula."""
    u, err = _require_compras('admin')
    if err:
        return err
    try:
        _compras.eliminar_usuario((request.json or {}).get('id'), actor_id=u['id'])
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    return jsonify({'ok': True})


# ── Categorías ─────────────────────────────────────────────────────────────────

# ── TELE DE LA SALA DE ESPERA (sala_espera.py) ────────────────────────────────
# Los videos NO pasan por aca (viven en Drive y en el mini PC de la tele): este
# servidor solo guarda los mensajes de la franja, la configuracion y el ultimo
# latido de la tele. Por que /pantalla y /latido son publicas: ver sala_espera.py.

import sala_espera as _sala


def _sala_resp(fn):
    try:
        return jsonify({'ok': True, **(fn() or {})})
    except _sala.ErrorSala as e:
        return jsonify({'ok': False, 'error': str(e)}), 400


@app.route('/api/sala/pantalla', methods=['GET'])
@rate_limit('30 per minute')
def sala_pantalla():
    return jsonify({'ok': True, **_sala.pantalla()})


@app.route('/api/sala/latido', methods=['POST'])
@rate_limit('10 per minute')
def sala_latido():
    return jsonify(_sala.registrar_latido(request.get_json(silent=True)))


@app.route('/api/sala/admin', methods=['GET'])
def sala_admin():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    return jsonify({'ok': True, **_sala.admin()})


@app.route('/api/sala/mensaje', methods=['POST'])
def sala_mensaje():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    d = request.get_json(silent=True) or {}
    return _sala_resp(lambda: {'mensaje': _sala.guardar_mensaje(
        d.get('texto'), d.get('desde'), d.get('hasta'), d.get('activo', True), d.get('id'))})


@app.route('/api/sala/mensaje/borrar', methods=['POST'])
def sala_mensaje_borrar():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    d = request.get_json(silent=True) or {}
    return _sala_resp(lambda: _sala.borrar_mensaje(d.get('id')))


@app.route('/api/sala/mensaje/mover', methods=['POST'])
def sala_mensaje_mover():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    d = request.get_json(silent=True) or {}
    return _sala_resp(lambda: _sala.mover_mensaje(d.get('id'), 1 if str(d.get('direccion')) in ('1', '+1') else -1))


@app.route('/api/sala/config', methods=['POST'])
def sala_config():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    d = request.get_json(silent=True) or {}
    return _sala_resp(lambda: {'config': _sala.guardar_config(d)})


@app.route('/api/sala/video/pausar', methods=['POST'])
def sala_video_pausar():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    d = request.get_json(silent=True) or {}
    return _sala_resp(lambda: _sala.pausar_video(d.get('ruta'), bool(d.get('pausado', True))))


@app.route('/api/sala/vimeo', methods=['POST'])
def sala_vimeo():
    """Agrega (con 'url'), enciende/apaga o renombra (con 'id') un video de Vimeo."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    d = request.get_json(silent=True) or {}
    if d.get('id'):
        return _sala_resp(lambda: _sala.cambiar_vimeo(
            d['id'], d.get('activo'), d.get('titulo')))
    return _sala_resp(lambda: {'video': _sala.agregar_vimeo(d.get('url'), d.get('titulo'))})


@app.route('/api/sala/vimeo/borrar', methods=['POST'])
def sala_vimeo_borrar():
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    d = request.get_json(silent=True) or {}
    return _sala_resp(lambda: _sala.borrar_vimeo(d.get('id')))


# ── TAREAS PARA TIEMPOS MUERTOS (tareas.py) ────────────────────────────────────
# La bolsa vive en la app de Compras: mismo login y mismo celular de cada persona.
# Lo que cada una ve lo decide su PUESTO (usuarios.puesto), no su rol.

import tareas as _tareas

try:
    _tareas.init_db()
    _n = _tareas.asegurar_catalogo_inicial()
    if _n:
        print(f'[tareas] catálogo sugerido cargado: {_n} tareas fijas')
except Exception as _e:
    print('[tareas] init_db error:', _e)


def _url_publica():
    return os.environ.get('PUBLIC_BACKEND_URL', 'https://ortodonciarichard.onrender.com').rstrip('/')


def _err400(e):
    return jsonify({'ok': False, 'error': str(e)}), 400


def _tarea_accion(u, fn, *extra):
    d = request.json or {}
    try:
        fn(d.get('id'), u, *[d.get(k, '') for k in extra])
    except (ValueError, TypeError) as e:
        return _err400(e)
    return jsonify({'ok': True})


@app.route('/api/compras/tareas', methods=['GET'])
def compras_tareas_bolsa():
    u, err = _require_compras('tareas')
    if err:
        return err
    return jsonify({'ok': True, **_tareas.bolsa(u), 'puesto': u.get('puesto', '')})


@app.route('/api/compras/tareas/sugerir', methods=['POST'])
def compras_tareas_sugerir():
    u, err = _require_compras('tareas')
    if err:
        return err
    return jsonify({'ok': True, 'tarea': _tareas.sugerir(u, (request.json or {}).get('minutos'))})


@app.route('/api/compras/tareas/tomar', methods=['POST'])
def compras_tareas_tomar():
    u, err = _require_compras('tareas')
    if err:
        return err
    return _tarea_accion(u, _tareas.tomar)


@app.route('/api/compras/tareas/soltar', methods=['POST'])
def compras_tareas_soltar():
    u, err = _require_compras('tareas')
    if err:
        return err
    return _tarea_accion(u, _tareas.soltar)


@app.route('/api/compras/tareas/terminar', methods=['POST'])
def compras_tareas_terminar():
    u, err = _require_compras('tareas')
    if err:
        return err
    return _tarea_accion(u, _tareas.terminar, 'nota')


def _equipo_por_puesto():
    return [{'id': x['id'], 'nombre': x['nombre'], 'puesto': x['puesto']}
            for x in _compras.listar_usuarios() if x.get('activo') and x.get('puesto')]


@app.route('/api/compras/tareas/admin', methods=['GET'])
def compras_tareas_admin():
    _, err = _require_compras('tareas_admin')
    if err:
        return err
    hoy = fechas.hoy_chile()
    return jsonify({'ok': True, 'tareas': _tareas.listar(estado=request.args.get('estado') or None),
                    'plantillas': _tareas.listar_plantillas(),
                    'config': _tareas.load_config(),
                    'propuesta': _tareas.obtener_propuesta(hoy),
                    'estimacion': _tareas.estimar_libre(hoy),
                    'equipo': _equipo_por_puesto(),
                    'puestos': _compras.PUESTOS_LABEL})


@app.route('/api/compras/tareas/encargo', methods=['POST'])
def compras_tareas_encargo():
    u, err = _require_compras('tareas_admin')
    if err:
        return err
    try:
        tid = _tareas.crear_encargo(request.json or {}, creada_por=u['id'])
    except (ValueError, TypeError) as e:
        return _err400(e)
    return jsonify({'ok': True, 'id': tid})


@app.route('/api/compras/tareas/descartar', methods=['POST'])
def compras_tareas_descartar():
    _, err = _require_compras('tareas_admin')
    if err:
        return err
    try:
        _tareas.descartar((request.json or {}).get('id'))
    except (ValueError, TypeError) as e:
        return _err400(e)
    return jsonify({'ok': True})


@app.route('/api/compras/tareas/plantillas', methods=['POST'])
def compras_tareas_plantilla_crear():
    _, err = _require_compras('tareas_admin')
    if err:
        return err
    try:
        pid = _tareas.crear_plantilla(request.json or {})
    except (ValueError, TypeError) as e:
        return _err400(e)
    return jsonify({'ok': True, 'id': pid})


@app.route('/api/compras/tareas/plantillas/actualizar', methods=['POST'])
def compras_tareas_plantilla_actualizar():
    _, err = _require_compras('tareas_admin')
    if err:
        return err
    d = request.json or {}
    try:
        _tareas.actualizar_plantilla(d.get('id'), d)
    except (ValueError, TypeError) as e:
        return _err400(e)
    return jsonify({'ok': True})


@app.route('/api/compras/tareas/plantillas/catalogo', methods=['POST'])
def compras_tareas_cargar_catalogo():
    _, err = _require_compras('tareas_admin')
    if err:
        return err
    return jsonify({'ok': True, 'creadas': _tareas.cargar_catalogo()})


@app.route('/api/compras/tareas/config', methods=['POST'])
def compras_tareas_config():
    _, err = _require_compras('tareas_admin')
    if err:
        return err
    return jsonify({'ok': True, 'config': _tareas.save_config(request.json or {})})


@app.route('/api/compras/tareas/propuesta/run', methods=['POST'])
def compras_tareas_propuesta_run():
    """Genera las tareas de hoy y arma la propuesta a mano. Con enviar=true además
    manda el correo (lo mismo que hace el horario de la mañana)."""
    _, err = _require_compras('tareas_admin')
    if err:
        return err
    d = request.json or {}
    r = _preparar_tareas_del_dia(fechas.hoy_chile(), enviar=bool(d.get('enviar')))
    return jsonify({'ok': True, **r})


@app.route('/api/compras/tareas/aprobar', methods=['POST'])
def compras_tareas_aprobar_sesion():
    """Aprobar desde la app (sesión de administrador), sin el link del correo."""
    _, err = _require_compras('tareas_admin')
    if err:
        return err
    d = request.json or {}
    try:
        p = _tareas.aprobar(d.get('fecha') or fechas.hoy_chile(), d.get('cambios'))
    except (ValueError, TypeError) as e:
        return _err400(e)
    return jsonify({'ok': True, 'propuesta': p})


@app.route('/api/compras/tareas/resumen', methods=['GET'])
def compras_tareas_resumen():
    _, err = _require_compras('tareas_admin')
    if err:
        return err
    hoy = fechas.hoy_chile()
    desde = request.args.get('desde') or (hoy - timedelta(days=hoy.weekday())).isoformat()
    hasta = request.args.get('hasta') or hoy.isoformat()
    try:
        return jsonify({'ok': True, 'resumen': _tareas.resumen(desde, hasta)})
    except ValueError as e:
        return _err400(e)


# El sitio propio de Tareas. Mismo login y misma sesión que Compras (las rutas de API
# siguen bajo /api/compras/tareas*); solo la página es distinta.

@app.route('/tareas')
def tareas_app():
    return send_from_directory('.', 'tareas.html')


@app.route('/tareas-app.js')
def tareas_app_js():
    return send_from_directory('.', 'tareas-app.js')


# Revisión de la propuesta desde el link del correo: la llave es un token firmado que
# vence en 16 h y solo sirve para ESA fecha. No da acceso a nada más de la app.

@app.route('/tareas/propuesta')
def tareas_propuesta_page():
    return send_from_directory('.', 'tareas_propuesta.html')


def _propuesta_por_token(token):
    r = _tareas.leer_token(token)
    if not r['ok']:
        msg = ('El link venció: abre la app de Compras → Tareas para revisar la propuesta.'
               if r['motivo'] == 'vencido' else 'Link inválido.')
        return None, (jsonify({'ok': False, 'error': msg, 'motivo': r['motivo']}), 403)
    return r['fecha'], None


@app.route('/api/tareas/propuesta', methods=['GET'])
@rate_limit('30 per minute')
def tareas_propuesta_ver():
    fecha, err = _propuesta_por_token(request.args.get('token'))
    if err:
        return err
    p = _tareas.obtener_propuesta(fecha)
    if not p:
        return jsonify({'ok': False, 'error': 'No hay propuesta para ese día'}), 404
    return jsonify({'ok': True, 'propuesta': p, 'equipo': _equipo_por_puesto(),
                    'puestos': _compras.PUESTOS_LABEL})


@app.route('/api/tareas/propuesta/aprobar', methods=['POST'])
@rate_limit('10 per minute')
def tareas_propuesta_aprobar():
    d = request.json or {}
    fecha, err = _propuesta_por_token(d.get('token'))
    if err:
        return err
    # Un encargo agregado desde la revisión entra como cualquier otro encargo.
    for e in d.get('encargos') or []:
        try:
            _tareas.crear_encargo(e)
        except (ValueError, TypeError) as ex:
            return _err400(ex)
    try:
        p = _tareas.aprobar(fecha, d.get('cambios'))
    except (ValueError, TypeError) as ex:
        return _err400(ex)
    return jsonify({'ok': True, 'propuesta': p})

# ── Personas de Tareas ──────────────────────────────────────────────────────────
# Mismos usuarios que Compras, administrados desde Tareas. Quien administra Tareas
# pero NO Compras solo puede crear gente sin acceso a Compras y no puede cambiarle la
# clave a alguien que sí lo tiene: si pudiera, se la cambiaría a un administrador de
# Compras y entraría como él.

def _persona_publica(x):
    return {'id': x['id'], 'nombre': x['nombre'], 'email': x['email'], 'puesto': x['puesto'],
            'rol_tareas': x.get('rol_tareas') or '', 'activo': x['activo'],
            'compras': x['rol'] != 'equipo',
            'rol_compras': _compras.ROLES_LABEL.get(x['rol'], x['rol'])}


@app.route('/api/compras/tareas/personas', methods=['GET'])
def compras_tareas_personas():
    _, err = _require_compras('tareas_admin')
    if err:
        return err
    return jsonify({'ok': True, 'personas': [_persona_publica(x) for x in _compras.listar_usuarios()]})


@app.route('/api/compras/tareas/personas', methods=['POST'])
def compras_tareas_personas_crear():
    _, err = _require_compras('tareas_admin')
    if err:
        return err
    d = request.json or {}
    try:
        uid = _compras.crear_usuario(d.get('email', ''), d.get('nombre', ''), d.get('password', ''),
                                     rol='equipo', puesto=d.get('puesto', ''),
                                     rol_tareas=d.get('rol_tareas') or 'personal')
    except ValueError as e:
        return _err400(e)
    return jsonify({'ok': True, 'id': uid})


@app.route('/api/compras/tareas/personas/actualizar', methods=['POST'])
def compras_tareas_personas_actualizar():
    u, err = _require_compras('tareas_admin')
    if err:
        return err
    d = request.json or {}
    try:
        uid = int(d.get('id'))
    except (TypeError, ValueError):
        return _err400('Falta la persona')
    objetivo = next((x for x in _compras.listar_usuarios() if x['id'] == uid), None)
    if not objetivo:
        return jsonify({'ok': False, 'error': 'Persona no encontrada'}), 404
    es_admin_compras = 'admin' in _compras.caps_de(u)
    if d.get('password') and objetivo['rol'] != 'equipo' and not es_admin_compras:
        return jsonify({'ok': False, 'error': 'Esta persona también usa Compras: su clave la '
                                              'cambia un administrador de Compras'}), 403
    if uid == u['id'] and d.get('rol_tareas') is not None and d.get('rol_tareas') != 'admin':
        return _err400('No puedes quitarte a ti mismo la administración de Tareas')
    try:
        _compras.actualizar_usuario(uid, puesto=d.get('puesto'), rol_tareas=d.get('rol_tareas'),
                                    password=d.get('password') or None,
                                    activo=d.get('activo') if objetivo['rol'] == 'equipo' else None)
    except ValueError as e:
        return _err400(e)
    return jsonify({'ok': True})


@app.route('/api/compras/categorias', methods=['GET'])
def compras_categorias():
    u, err = _require_compras('stock')
    if err:
        return err
    return jsonify({'ok': True, 'categorias': _compras.listar_categorias(
        incluir_archivadas=request.args.get('todas') == '1',
        solo_ambito=_ambito_de(u))})

@app.route('/api/compras/categorias', methods=['POST'])
def compras_categorias_crear():
    _, err = _require_compras('admin')
    if err:
        return err
    d = request.json or {}
    try:
        cid = _compras.crear_categoria(d.get('nombre', ''), d.get('ambito', 'operacion'))
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    return jsonify({'ok': True, 'id': cid})

@app.route('/api/compras/categorias/actualizar', methods=['POST'])
def compras_categorias_actualizar():
    _, err = _require_compras('admin')
    if err:
        return err
    d = request.json or {}
    try:
        if d.get('nombre') or d.get('ambito'):
            _compras.renombrar_categoria(d.get('id'), d.get('nombre') or None,
                                         d.get('ambito') or None)
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    if 'archivada' in d:
        _compras.archivar_categoria(d.get('id'), bool(d['archivada']))
    return jsonify({'ok': True})


# ── Proveedores ────────────────────────────────────────────────────────────────

@app.route('/api/compras/proveedores', methods=['GET'])
def compras_proveedores():
    u, err = _require_compras('compras_ver')
    if err:
        return err
    return jsonify({'ok': True, 'proveedores': _compras.listar_proveedores(
        buscar=request.args.get('buscar', ''),
        incluir_archivados=request.args.get('todos') == '1',
        solo_ambito=_ambito_de(u))})

@app.route('/api/compras/proveedores', methods=['POST'])
def compras_proveedores_crear():
    _, err = _require_compras('registrar')
    if err:
        return err
    d = request.json or {}
    try:
        pid = _compras.crear_proveedor(d.get('nombre', ''), d.get('rut', ''),
                                       d.get('contacto', ''), d.get('notas', ''))
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    return jsonify({'ok': True, 'id': pid})

@app.route('/api/compras/proveedores/actualizar', methods=['POST'])
def compras_proveedores_actualizar():
    u, err = _require_compras('registrar')
    if err:
        return err
    d = request.json or {}
    pid = d.pop('id', None)
    # Marcar o desmarcar un proveedor como confidencial es de admin: si lo pudiera
    # tocar el rol inventario, se sacaría la restricción solo.
    if 'confidencial' in d and not _compras.tiene_cap(u['rol'], 'admin'):
        return jsonify({'ok': False, 'error': 'Solo un administrador puede cambiar eso'}), 403
    if _ambito_de(u) and _compras.proveedor_confidencial(pid):
        return jsonify({'ok': False, 'error': 'Proveedor no encontrado'}), 404
    try:
        d.update(_pedidos.limpiar_contacto(d))
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    _compras.actualizar_proveedor(pid, **{k: v for k, v in d.items()})
    return jsonify({'ok': True})

@app.route('/api/compras/proveedores/<int:pid>/uso', methods=['GET'])
def compras_proveedores_uso(pid):
    _, err = _require_compras('admin')
    if err:
        return err
    return jsonify({'ok': True, 'uso': _compras.uso_proveedor(pid)})

@app.route('/api/compras/proveedores/eliminar', methods=['POST'])
def compras_proveedores_eliminar():
    """Borra un proveedor mal anotado, traspasando antes sus pagos si los tiene."""
    _, err = _require_compras('admin')
    if err:
        return err
    d = request.json or {}
    try:
        movido = _compras.eliminar_proveedor(d.get('id'), destino_id=d.get('destino_id'),
                                             sin_proveedor=bool(d.get('sin_proveedor')))
    except (ValueError, TypeError) as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    return jsonify({'ok': True, 'movido': movido})


# ── Productos + códigos ────────────────────────────────────────────────────────

@app.route('/api/compras/productos', methods=['GET'])
def compras_productos():
    u, err = _require_compras('stock')
    if err:
        return err
    prods = _compras.listar_productos(buscar=request.args.get('buscar', ''),
                                      incluir_archivados=request.args.get('todos') == '1')
    # adjuntar última compra si se pide (para la vista de stock)
    if request.args.get('detalle') == '1':
        for p in prods:
            p['ultima_compra'] = _compras.ultima_compra_producto(p['id'], solo_ambito=_ambito_de(u))
    return jsonify({'ok': True, 'productos': prods})

@app.route('/api/compras/productos/<int:pid>', methods=['GET'])
def compras_producto_detalle(pid):
    u, err = _require_compras('stock')
    if err:
        return err
    p = _compras.obtener_producto(pid)
    if not p:
        return jsonify({'ok': False, 'error': 'Producto no encontrado'}), 404
    amb = _ambito_de(u)
    p['ultima_compra'] = _compras.ultima_compra_producto(pid, solo_ambito=amb)
    p['historial_precios'] = _compras.historial_precios(pid, solo_ambito=amb)
    p['movimientos'] = _compras.movimientos_producto(pid)
    return jsonify({'ok': True, 'producto': p})

@app.route('/api/compras/productos', methods=['POST'])
def compras_productos_crear():
    _, err = _require_compras('registrar')
    if err:
        return err
    d = request.json or {}
    try:
        pid = _compras.crear_producto(
            d.get('nombre', ''), d.get('categoria_prod', ''),
            d.get('unidad', 'unidad'), d.get('stock_minimo', 0),
            d.get('notas', ''), d.get('stock_inicial', 0))
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    # opcional: mapear un código escaneado al crear
    if d.get('codigo'):
        try:
            _compras.agregar_codigo(pid, d['codigo'], d.get('codigo_origen', 'fabricante'))
        except ValueError:
            pass
    return jsonify({'ok': True, 'id': pid})

@app.route('/api/compras/productos/actualizar', methods=['POST'])
def compras_productos_actualizar():
    _, err = _require_compras('registrar')
    if err:
        return err
    d = request.json or {}
    try:
        _compras.actualizar_producto(d.pop('id', None), **{k: v for k, v in d.items()})
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    return jsonify({'ok': True})

@app.route('/api/compras/productos/eliminar', methods=['POST'])
def compras_productos_eliminar():
    """Borra un producto DE VERDAD. Solo permitido (por compras.eliminar_producto) si
    nunca tuvo compras registradas; si no, sugiere archivar (rol admin, es destructivo)."""
    _, err = _require_compras('admin')
    if err:
        return err
    try:
        _compras.eliminar_producto((request.json or {}).get('id'))
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    return jsonify({'ok': True})

@app.route('/api/compras/productos/fusionar', methods=['POST'])
def compras_productos_fusionar():
    """Junta dos productos que son el mismo (compras, movimientos, códigos y stock
    pasan al que queda; el otro desaparece). Rol admin: deshacerlo es a mano."""
    u, err = _require_compras('admin')
    if err:
        return err
    b = request.json or {}
    try:
        r = _compras.fusionar_productos(b.get('origen_id'), b.get('destino_id'),
                                        usuario_id=u['id'],
                                        forzar_unidad=bool(b.get('forzar_unidad')))
    except (ValueError, TypeError) as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    return jsonify({'ok': True, **r})

@app.route('/api/compras/productos/duplicados', methods=['GET'])
def compras_productos_duplicados():
    """Pares de productos que probablemente son el mismo, para revisar y fusionar."""
    _, err = _require_compras('admin')
    if err:
        return err
    return jsonify({'ok': True, 'pares': _compras.posibles_duplicados()})

@app.route('/api/compras/productos/codigo', methods=['POST'])
def compras_producto_codigo():
    """Mapea un código (barras/QR) a un producto (mapeo-al-primer-escaneo)."""
    _, err = _require_compras('registrar')
    if err:
        return err
    d = request.json or {}
    try:
        nuevo = _compras.agregar_codigo(d.get('producto_id'), d.get('codigo', ''),
                                        d.get('origen', 'fabricante'))
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    return jsonify({'ok': True, 'nuevo': nuevo})

@app.route('/api/compras/productos/generar-codigo', methods=['POST'])
def compras_producto_generar_codigo():
    """Genera un código propio para un producto sin código de fabricante y (opcional)
    lo encola para imprimir su etiqueta."""
    _, err = _require_compras('registrar')
    if err:
        return err
    d = request.json or {}
    pid = d.get('producto_id')
    codigo = _compras.generar_codigo_propio(pid)
    if d.get('imprimir'):
        _compras.encolar_impresion(pid, codigo, int(d.get('cantidad', 1)))
    return jsonify({'ok': True, 'codigo': codigo})


# ── Escaneo / salida de stock ──────────────────────────────────────────────────

@app.route('/api/compras/codigo/<path:codigo>', methods=['GET'])
def compras_resolver_codigo(codigo):
    """Resuelve un código escaneado a su producto. 404 = código no mapeado (el
    frontend ofrece asociarlo a un producto)."""
    _, err = _require_compras('escanear')
    if err:
        return err
    p = _compras.producto_por_codigo(codigo)
    if not p:
        return jsonify({'ok': False, 'error': 'Código no reconocido'}), 404
    return jsonify({'ok': True, 'producto': p})

@app.route('/api/compras/salida', methods=['POST'])
def compras_salida():
    """Descuenta stock. Acepta {codigo} (escaneo) o {producto_id}."""
    u, err = _require_compras('escanear')
    if err:
        return err
    d = request.json or {}
    cant = float(d.get('cantidad', 1) or 1)
    motivo = d.get('motivo', 'Consumo')
    if d.get('codigo'):
        prod, nuevo = _compras.salida_por_codigo(d['codigo'], cant, motivo, u['id'])
        if not prod:
            return jsonify({'ok': False, 'error': 'Código no reconocido'}), 404
    elif d.get('producto_id'):
        nuevo = _compras.registrar_movimiento(d['producto_id'], 'salida', cant, motivo, u['id'])
        prod = _compras.obtener_producto(d['producto_id'])
    else:
        return jsonify({'ok': False, 'error': 'Falta código o producto'}), 400
    return jsonify({'ok': True, 'producto': {'id': prod['id'], 'nombre': prod['nombre'],
                    'unidad': prod['unidad']}, 'stock_actual': nuevo})


# ── Movimientos de stock (entrada/salida/ajuste manual) ────────────────────────

@app.route('/api/compras/movimiento', methods=['POST'])
def compras_movimiento():
    u, err = _require_compras('registrar')
    if err:
        return err
    d = request.json or {}
    try:
        nuevo = _compras.registrar_movimiento(d.get('producto_id'), d.get('tipo'),
                                              d.get('cantidad'), d.get('motivo', ''), u['id'])
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    return jsonify({'ok': True, 'stock_actual': nuevo})

@app.route('/api/compras/alertas', methods=['GET'])
def compras_alertas():
    _, err = _require_compras('stock')
    if err:
        return err
    return jsonify({'ok': True, 'productos': _compras.productos_bajo_minimo()})


@app.route('/api/compras/dolar', methods=['GET'])
@rate_limit("120 per hour")
def compras_dolar():
    """Dólar observado (Banco Central) de una fecha, para proponer el tipo de cambio
    al registrar una compra en USD. ?fecha=YYYY-MM-DD (por defecto hoy).
    Responde 200 con {ok:false} si no se pudo obtener — el frontend simplemente deja
    el campo vacío para escribirlo a mano; nunca bloquea el registro de la compra."""
    _, err = _require_compras('registrar')
    if err:
        return err
    import dolar as _dolar
    try:
        r = _dolar.observado(request.args.get('fecha') or None)
    except Exception as e:
        print('[dolar] error inesperado:', e)
        r = None
    if not r:
        return jsonify({'ok': False, 'error': 'No se pudo obtener el dólar observado'})
    return jsonify({'ok': True, **r})


# ── Compras (cabecera + ítems) ─────────────────────────────────────────────────

@app.route('/api/compras/compras', methods=['GET'])
def compras_listar():
    u, err = _require_compras('historial')
    if err:
        return err
    a = request.args
    desde = a.get('desde') or None
    # Inventario: solo los últimos meses, se pida lo que se pida.
    minimo = _compras.historial_desde_minimo() if _ambito_de(u) else None
    if minimo and (not desde or desde < minimo):
        desde = minimo
    return jsonify({'ok': True, 'desde_minimo': minimo, 'compras': _compras.listar_compras(
        desde=desde, hasta=a.get('hasta') or None,
        proveedor_id=a.get('proveedor_id') or None, categoria_id=a.get('categoria_id') or None,
        tipo_gasto=a.get('tipo_gasto') or None, solo_ambito=_ambito_de(u),
        forma_pago=a.get('forma_pago') or None,
        # Con un período o una tarjeta elegidos se trae todo: para cuadrar contra la
        # cartola, una lista cortada en 200 daría un total que no calza.
        limite=5000 if (desde or a.get('forma_pago')) else 200)})

@app.route('/api/compras/compras/<int:cid>', methods=['GET'])
def compras_obtener(cid):
    u, err = _require_compras('compras_ver')
    if err:
        return err
    c = _compra_abrible(u, cid)
    if not c:
        return jsonify({'ok': False, 'error': 'Compra no encontrada'}), 404
    return jsonify({'ok': True, 'compra': c})

@app.route('/api/compras/compras', methods=['POST'])
def compras_crear():
    u, err = _require_compras('registrar')
    if err:
        return err
    d = request.json or {}
    cab = d.get('cabecera') or {}
    malo = _destino_oculto(u, cab.get('categoria_id'), cab.get('proveedor_id'))
    if malo:
        return jsonify({'ok': False, 'error': malo}), 400
    try:
        cid = _compras.crear_compra(cab, d.get('items', []), u['id'])
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    return jsonify({'ok': True, 'id': cid})

@app.route('/api/compras/por-detallar', methods=['GET'])
def compras_por_detallar():
    """Facturas que otra persona ingresó sin productos y esperan que alguien los
    registre (factura en dos manos). El rol inventario solo ve las que puede abrir."""
    u, err = _require_compras('registrar')
    if err:
        return err
    return jsonify({'ok': True, 'compras': _compras.listar_compras(
        detalle='pendiente', solo_ambito=_ambito_de(u), limite=5000)})

@app.route('/api/compras/compras/detallar', methods=['POST'])
def compras_detallar():
    """Ingresa los productos de una factura pendiente: suma stock e historial de
    precios, sin tocar el total de la factura (ver compras.detallar_compra)."""
    u, err = _require_compras('registrar')
    if err:
        return err
    d = request.json or {}
    cid = d.get('id')
    # Mismo molde que compras/actualizar: no se puede detallar lo que no se puede ver.
    if not _compras.obtener_compra(cid, solo_ambito=_ambito_de(u)):
        return jsonify({'ok': False, 'error': 'Compra no encontrada'}), 404
    try:
        r = _compras.detallar_compra(cid, d.get('items') or [], usuario_id=u['id'])
    except (ValueError, TypeError) as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    return jsonify({'ok': True, **r})

@app.route('/api/compras/compras/actualizar', methods=['POST'])
def compras_actualizar():
    """Edita la cabecera de una compra (agregar costo de importación que llega después,
    ajustar despacho/tipo de cambio/moneda, etc.). Recalcula el total."""
    u, err = _require_compras('registrar')
    if err:
        return err
    d = request.json or {}
    cid = d.pop('id', None)
    # Editar compras ya registradas es de admin y registro: Inventario ve su Historial
    # pero no lo edita. Y nadie edita lo que no ve (un sueldo, un proveedor confidencial)
    # ni mueve una compra hacia algo que no ve.
    if not _compras.tiene_cap(u['rol'], 'editar_compras'):
        return jsonify({'ok': False, 'error': 'Compra no encontrada'}), 404
    amb = _ambito_de(u)
    if amb:
        if not _compras.obtener_compra(cid, solo_ambito=amb):
            return jsonify({'ok': False, 'error': 'Compra no encontrada'}), 404
        if _compras.proveedor_confidencial(d.get('proveedor_id')):
            return jsonify({'ok': False, 'error': 'Proveedor no válido'}), 400
        if d.get('categoria_id') and int(d['categoria_id']) not in {
                c['id'] for c in _compras.listar_categorias(solo_ambito=amb)}:
            return jsonify({'ok': False, 'error': 'Categoría no válida'}), 400
    try:
        res = _compras.actualizar_compra(cid, d)
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    return jsonify({'ok': True, **res})

@app.route('/api/compras/compras/editar', methods=['POST'])
def compras_editar():
    """Edición completa de una compra (cabecera, productos y cuotas) desde el
    formulario de Nueva compra. El stock se ajusta por la diferencia."""
    u, err = _require_compras('registrar')
    if err:
        return err
    d = request.json or {}
    if not _compras.tiene_cap(u['rol'], 'editar_compras'):
        return jsonify({'ok': False, 'error': 'Compra no encontrada'}), 404
    try:
        cid = int(d.get('id'))
    except (TypeError, ValueError):
        return jsonify({'ok': False, 'error': 'Compra no válida'}), 400
    if not _compras.obtener_compra(cid, solo_ambito=_ambito_de(u)):
        return jsonify({'ok': False, 'error': 'Compra no encontrada'}), 404
    cab = d.get('cabecera') or {}
    malo = _destino_oculto(u, cab.get('categoria_id'), cab.get('proveedor_id'))
    if malo:
        return jsonify({'ok': False, 'error': malo}), 400
    try:
        res = _compras.editar_compra(cid, cab, d.get('items', []), u['id'])
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    return jsonify({'ok': True, **res})

@app.route('/api/compras/compras/eliminar', methods=['POST'])
def compras_eliminar():
    _, err = _require_compras('admin')
    if err:
        return err
    _compras.eliminar_compra((request.json or {}).get('id'))
    return jsonify({'ok': True})


# ── Foto de la factura/boleta (respaldo; OCR es Fase 3) ────────────────────────

@app.route('/api/compras/foto', methods=['POST'])
def compras_foto_subir():
    _, err = _require_compras('registrar')
    if err:
        return err
    f = request.files.get('file')
    if not f:
        return jsonify({'ok': False, 'error': 'Falta el archivo'}), 400
    _compras.FOTOS_DIR.mkdir(parents=True, exist_ok=True)
    ext = os.path.splitext(f.filename or '')[1].lower()
    if ext not in ('.jpg', '.jpeg', '.png', '.webp', '.pdf'):
        ext = '.jpg'
    nombre = f"{_compras.ahora_cl().strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(4)}{ext}"
    f.save(str(_compras.FOTOS_DIR / nombre))
    return jsonify({'ok': True, 'foto_path': nombre})

@app.route('/api/compras/foto/<path:nombre>', methods=['GET'])
def compras_foto_ver(nombre):
    u, err = _require_compras('compras_ver')
    if err:
        return err
    if '/' in nombre or '\\' in nombre or '..' in nombre:
        return jsonify({'ok': False, 'error': 'Nombre inválido'}), 400
    if _ambito_de(u) or not _compras.tiene_cap(u['rol'], 'historial'):
        cid = _compras.compra_de_foto(nombre)
        if not cid or not _compra_abrible(u, cid):
            return jsonify({'ok': False, 'error': 'No encontrado'}), 404
    return send_from_directory(str(_compras.FOTOS_DIR), nombre)


# ── Reportes + export Excel ────────────────────────────────────────────────────

@app.route('/api/compras/reportes', methods=['GET'])
def compras_reportes():
    u, err = _require_compras('reportes')
    if err:
        return err
    a = request.args
    # ?ambito=operacion|administracion acota el informe a insumos/materiales o a
    # sueldos/impuestos. Un rol con solo_operacion queda forzado a 'operacion'.
    ambito = _ambito_de(u) or (a.get('ambito') if a.get('ambito') in _compras.AMBITOS else None)
    return jsonify({'ok': True, 'reporte': _compras.resumen_gastos(
        desde=a.get('desde') or None, hasta=a.get('hasta') or None, ambito=ambito)})

@app.route('/api/compras/export.xlsx', methods=['GET'])
def compras_export():
    _, err = _require_compras('reportes')
    if err:
        return err
    from openpyxl import Workbook
    from io import BytesIO
    a = request.args
    filas = _compras.filas_export(desde=a.get('desde') or None, hasta=a.get('hasta') or None)
    wb = Workbook()
    ws = wb.active
    ws.title = 'Compras'
    cols = ['Fecha', 'Proveedor', 'Tipo doc', 'N° doc', 'Forma pago', 'Tipo gasto',
            'Categoría', 'Producto', 'Marca', 'Cantidad', 'Precio unitario', 'Subtotal',
            'Moneda', 'Tipo cambio', 'Despacho', 'Importación (CLP)', 'Total (moneda)', 'Total CLP',
            'Naturaleza']
    ws.append(cols)
    for r in filas:
        ws.append([r.get('fecha'), r.get('proveedor'), r.get('tipo_doc'), r.get('nro_doc'),
                   r.get('forma_pago'), r.get('tipo_gasto'), r.get('categoria'), r.get('producto'),
                   r.get('marca'), r.get('cantidad'), r.get('precio_unitario'), r.get('subtotal'),
                   r.get('moneda'), r.get('tipo_cambio'), r.get('costo_despacho'),
                   r.get('costo_importacion'), r.get('total'), r.get('total_clp'),
                   _compras.NATURALEZAS.get(r.get('naturaleza'), r.get('naturaleza'))])
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    from flask import Response
    return Response(buf.read(),
                    mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                    headers={'Content-Disposition': 'attachment; filename=compras.xlsx'})


# ── QR + cola de impresión (agente en el PC de la clínica) ─────────────────────

@app.route('/api/compras/qr/<path:codigo>.png', methods=['GET'])
def compras_qr(codigo):
    """Genera el PNG del QR de un código, para mostrar/imprimir la etiqueta."""
    try:
        import segno
    except ImportError:
        return jsonify({'ok': False, 'error': 'segno no instalado'}), 500
    from io import BytesIO
    from flask import Response
    buf = BytesIO()
    segno.make(codigo, error='m').save(buf, kind='png', scale=6, border=2)
    buf.seek(0)
    return Response(buf.read(), mimetype='image/png')

@app.route('/api/compras/impresion/cola', methods=['GET'])
def compras_impresion_cola():
    if not _print_autorizado():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    return jsonify({'ok': True, 'trabajos': _compras.cola_pendiente()})

@app.route('/api/compras/impresion/marcar', methods=['POST'])
def compras_impresion_marcar():
    if not _print_autorizado():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    d = request.json or {}
    _compras.marcar_impresion(d.get('id'), d.get('estado', 'impreso'))
    return jsonify({'ok': True})

@app.route('/api/compras/impresion/encolar', methods=['POST'])
def compras_impresion_encolar():
    _, err = _require_compras('registrar')
    if err:
        return err
    d = request.json or {}
    if not d.get('producto_id') or not (d.get('codigo') or '').strip():
        return jsonify({'ok': False, 'error': 'Falta el producto o el código'}), 400
    try:
        cantidad = int(d.get('cantidad', 1))
    except (TypeError, ValueError):
        cantidad = 0
    if not (1 <= cantidad <= 500):
        return jsonify({'ok': False, 'error': 'Cantidad inválida (1 a 500)'}), 400
    jid = _compras.encolar_impresion(d.get('producto_id'), d.get('codigo', ''), cantidad)
    return jsonify({'ok': True, 'id': jid})


# ── Hojas de stickers: imprimir la cola desde el navegador (sin térmica) ───────

def _estado_etiquetas():
    return {'ok': True, 'formato': _compras.formato_etiquetas(),
            'hoja': _compras.hoja_actual(), 'cola': _compras.cola_pendiente(),
            'plan': _compras.planificar_etiquetas()}

@app.route('/api/compras/etiquetas/estado', methods=['GET'])
def compras_etiquetas_estado():
    """Todo lo que necesita la pestaña Etiquetas: formato de la hoja, qué posiciones
    ya se usaron, la cola y la vista previa de cómo quedaría la impresión."""
    _, err = _require_compras('registrar')
    if err:
        return err
    return jsonify(_estado_etiquetas())

@app.route('/api/compras/etiquetas/posiciones', methods=['POST'])
def compras_etiquetas_posiciones():
    """Marca a mano posiciones de la hoja abierta como usadas o libres."""
    _, err = _require_compras('registrar')
    if err:
        return err
    d = request.json or {}
    try:
        _compras.marcar_posiciones(d.get('posiciones', []), bool(d.get('usada', True)))
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    return jsonify(_estado_etiquetas())

@app.route('/api/compras/etiquetas/nueva-hoja', methods=['POST'])
def compras_etiquetas_nueva_hoja():
    _, err = _require_compras('registrar')
    if err:
        return err
    _compras.nueva_hoja()
    return jsonify(_estado_etiquetas())

@app.route('/api/compras/etiquetas/formato', methods=['POST'])
def compras_etiquetas_formato():
    """Formato de la hoja y calibración de la impresora (ajuste_x / ajuste_y)."""
    _, err = _require_compras('registrar')
    if err:
        return err
    d = request.json or {}
    try:
        _compras.guardar_formato_etiquetas(d.get('campos', {}), bool(d.get('restaurar')))
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    return jsonify(_estado_etiquetas())

@app.route('/api/compras/etiquetas/cola', methods=['POST'])
def compras_etiquetas_cola():
    """Cambia la cantidad de un trabajo de la cola (0 = quitarlo)."""
    _, err = _require_compras('registrar')
    if err:
        return err
    d = request.json or {}
    try:
        _compras.cambiar_cantidad_impresion(d.get('id'), d.get('cantidad', 0))
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    return jsonify(_estado_etiquetas())

@app.route('/api/compras/etiquetas/confirmar', methods=['POST'])
def compras_etiquetas_confirmar():
    """La impresión salió bien: marca las posiciones usadas y vacía la cola.
    Exige la firma de la vista previa (si la cola cambió en medio, se rechaza)."""
    _, err = _require_compras('registrar')
    if err:
        return err
    try:
        r = _compras.confirmar_etiquetas((request.json or {}).get('firma', ''))
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 409
    return jsonify({**_estado_etiquetas(), 'impresas': r['impresas']})


# ── Importación histórica (one-shot: catálogo + compras 2023-2026 de los Excel) ─

@app.route('/api/compras/importar-historico', methods=['POST'])
def compras_importar_historico():
    """Carga masiva del seed.json generado desde los Excel históricos. Multipart
    'file' (patrón /api/pacientes/importar). Idempotente: reemplaza lo previamente
    importado (marcador '[hist]' en notas) sin tocar compras hechas a mano ni stock.
    Protegido por sesión admin de compras."""
    u, err = _require_compras('admin')
    if err:
        return err
    f = request.files.get('file')
    if not f:
        return jsonify({'ok': False, 'error': 'Falta el archivo seed.json (multipart "file")'}), 400
    import importar_historico
    try:
        seed = json.loads(f.read().decode('utf-8'))
        resumen = importar_historico.importar(seed, u['id'])
    except (ValueError, KeyError) as e:
        return jsonify({'ok': False, 'error': f'Seed inválido: {e}'}), 400
    return jsonify({'ok': True, **resumen})


# ── Solicitudes de compra (pendientes + sugerencias por consumo) ───────────────

@app.route('/api/compras/solicitudes', methods=['GET'])
def compras_solicitudes():
    _, err = _require_compras('solicitar')
    if err:
        return err
    return jsonify({'ok': True, 'pendientes': _compras.listar_pendientes()})

@app.route('/api/compras/solicitudes/sugerencias', methods=['GET'])
def compras_solicitudes_sugerencias():
    _, err = _require_compras('solicitar')
    if err:
        return err
    cob = int(request.args.get('cobertura', 60) or 60)
    return jsonify({'ok': True, 'sugerencias': _compras.productos_sugeridos(cob)})

@app.route('/api/compras/solicitudes/sugerir', methods=['GET'])
def compras_solicitudes_sugerir():
    """Sugiere una cantidad para UN producto, según su consumo/historial."""
    _, err = _require_compras('pedir')
    if err:
        return err
    pid = request.args.get('producto_id')
    if not pid:
        return jsonify({'ok': False, 'error': 'Falta producto_id'}), 400
    cob = int(request.args.get('cobertura', 60) or 60)
    return jsonify({'ok': True, 'sugerencia': _compras.sugerir_cantidad(int(pid), cob)})

@app.route('/api/compras/solicitudes', methods=['POST'])
def compras_solicitudes_crear():
    u, err = _require_compras('solicitar')
    if err:
        return err
    d = request.json or {}
    try:
        ya = _pedidos.ya_pedidos([i.get('producto_id') for i in d.get('items') or []])
        n = _compras.crear_solicitud(d.get('items', []), u['id'], d.get('nota', ''))
    except (ValueError, TypeError) as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    if n:
        _notificar_solicitud_admins(u, d.get('items', []))
    return jsonify({'ok': True, 'n': n, 'ya_pedidos': ya})

@app.route('/api/compras/solicitudes/cancelar', methods=['POST'])
def compras_solicitudes_cancelar():
    """Quita un pendiente entero, con lo que pidieron todos. Cada persona retira lo suyo
    con `pedir/anular`."""
    _, err = _require_compras('registrar')
    if err:
        return err
    _compras.cancelar_pendiente((request.json or {}).get('id'))
    return jsonify({'ok': True})


# ── Pedidos: del chat a un pedido listo para confirmar (ver pedidos.py) ─────────

@app.route('/api/compras/solicitudes/interpretar', methods=['POST'])
def compras_solicitudes_interpretar():
    """Lee una lista pegada del chat y propone productos. No guarda nada."""
    _, err = _require_compras('solicitar')
    if err:
        return err
    try:
        return jsonify({'ok': True, 'lineas': _pedidos.interpretar(
            str((request.json or {}).get('texto') or '')[:20000])})
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400

@app.route('/api/compras/pedidos', methods=['GET'])
def compras_pedidos():
    _, err = _require_compras('solicitar')
    if err:
        return err
    return jsonify({'ok': True, **_pedidos.tablero()})

@app.route('/api/compras/pedidos/<accion>', methods=['POST'])
def compras_pedidos_accion(accion):
    """editar {id, ...campos} · marcar {ids} · pendiente {id} · llegado {id}
    asociar {id, producto_id} · descartar {id, motivo} (lo pedido fuera del catálogo)"""
    u, err = _require_compras('registrar')
    if err:
        return err
    d = request.json or {}
    try:
        if accion == 'editar':
            _pedidos.editar(int(d.get('id') or 0), {k: d[k] for k in (
                'cantidad', 'nota', 'proveedor_id', 'url', 'codigo') if k in d})
        elif accion == 'marcar':
            return jsonify({'ok': True, 'n': _pedidos.marcar_pedido(d.get('ids'), u['id'])})
        elif accion == 'pendiente':
            _pedidos.volver_a_pendiente(int(d.get('id') or 0))
        elif accion == 'llegado':
            _pedidos.marcar_llegado(int(d.get('id') or 0))
        elif accion == 'asociar':
            _pedidos.asociar(int(d.get('id') or 0), d.get('producto_id'))
        elif accion == 'descartar':
            _pedidos.descartar(int(d.get('id') or 0), d.get('motivo'))
        else:
            return jsonify({'ok': False, 'error': 'Acción desconocida'}), 404
    except (ValueError, TypeError) as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    return jsonify({'ok': True})

# «Pedir insumos»: lo único que ve el rol `pedidos`. Nada de acá devuelve un precio a quien
# no tenga `compras_ver`.

@app.route('/api/compras/pedir/catalogo', methods=['GET'])
def compras_pedir_catalogo():
    u, err = _require_compras('pedir')
    if err:
        return err
    return jsonify({'ok': True, 'productos': _pedidos.catalogo(
        con_precios=_compras.tiene_cap(u['rol'], 'compras_ver'))})

@app.route('/api/compras/pedir/mios', methods=['GET'])
def compras_pedir_mios():
    u, err = _require_compras('pedir')
    if err:
        return err
    return jsonify({'ok': True, 'pedidos': _pedidos.mios(u['id'])})

@app.route('/api/compras/pedir', methods=['POST'])
def compras_pedir():
    """{producto_id, cantidad?, urgente?, nota?}. Solo lo urgente avisa por correo: lo demás
    sale en el resumen diario (un correo por cada insumo no lo leería nadie)."""
    u, err = _require_compras('pedir')
    if err:
        return err
    d = request.json or {}
    try:
        ya = _pedidos.ya_pedidos([d.get('producto_id')])
        n = _compras.crear_solicitud([d], u['id'])
    except (ValueError, TypeError) as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    if n and d.get('urgente'):
        p = _compras.obtener_producto(d.get('producto_id')) or {}
        _notificar_pedido_urgente(u, p.get('nombre'), d.get('cantidad'), d.get('nota'))
    return jsonify({'ok': True, 'n': n, 'ya_pedidos': ya})

@app.route('/api/compras/pedir/libre', methods=['POST'])
def compras_pedir_libre():
    """Algo que no está en el catálogo. Formulario con texto y, si se quiere, una foto."""
    u, err = _require_compras('pedir')
    if err:
        return err
    d, f, nombre = request.form, request.files.get('foto'), None
    urgente = d.get('urgente') == '1'
    if f:
        ext = os.path.splitext(f.filename or '')[1].lower()
        if ext not in ('.jpg', '.jpeg', '.png', '.webp'):
            return jsonify({'ok': False, 'error': 'La foto tiene que ser JPG, PNG o WEBP'}), 400
        nombre = f"pedido-{_compras.ahora_cl().strftime('%Y%m%d')}-{secrets.token_hex(8)}{ext}"
    try:
        lid = _pedidos.pedir_libre(u['id'], d.get('texto'), d.get('cantidad'), urgente,
                                   d.get('nota'), nombre)
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    if f:
        _compras.FOTOS_DIR.mkdir(parents=True, exist_ok=True)
        f.save(str(_compras.FOTOS_DIR / nombre))
    if urgente:
        _notificar_pedido_urgente(u, d.get('texto'), d.get('cantidad'), d.get('nota'))
    return jsonify({'ok': True, 'id': lid})

@app.route('/api/compras/pedir/anular', methods=['POST'])
def compras_pedir_anular():
    u, err = _require_compras('pedir')
    if err:
        return err
    try:
        _pedidos.anular(int((request.json or {}).get('id') or 0), u['id'])
    except (ValueError, TypeError) as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    return jsonify({'ok': True})

@app.route('/api/compras/pedir/foto/<int:lid>', methods=['GET'])
def compras_pedir_foto(lid):
    """La foto de un pedido: la ve quien lo pidió y quien compra."""
    u, err = _require_compras('pedir')
    if err:
        return err
    foto = _pedidos.foto_de(lid)
    if not foto or (foto[1] != u['id'] and not _compras.tiene_cap(u['rol'], 'solicitar')):
        return jsonify({'ok': False, 'error': 'No encontrado'}), 404
    return send_from_directory(str(_compras.FOTOS_DIR), foto[0])

def _notificar_pedido_urgente(usuario, que, cantidad, nota):
    """Aviso inmediato a la clínica. Best-effort: el pedido ya quedó guardado."""
    try:
        from html import escape
        cuerpo = (f"<p style='margin:0 0 12px;font-size:16px;'><b>{escape(str(que or ''))}</b></p>"
                  f"<p style='margin:0 0 12px;'>Cantidad: {escape(str(cantidad or 'queda poco, sin cantidad'))}</p>"
                  + (f"<p style='margin:0 0 12px;'>Nota: {escape(str(nota)[:300])}</p>" if nota else '') +
                  f"<p style='margin:0 0 12px;'>Lo pidió {escape(usuario.get('nombre') or '')}.</p>"
                  f"<p style='margin:0;'><a href='{_pedidos.URL_SITIO}#solicitudes'>Ver en Compras</a></p>")
        notify._enviar_email_recepcion('🔴 Insumo urgente', notify._email_layout('Insumo urgente', cuerpo))
    except Exception as e:
        print('[compras] no se pudo avisar el pedido urgente:', e)


@app.route('/api/compras/pendientes/resumen', methods=['GET'])
def compras_pendientes_resumen():
    """Sección «Compras pendientes» para el correo diario del Dr. Alberto: la pide la
    rutina de revision-evoluciones y pega el `html` tal cual. Protegido por ADMIN_TOKEN."""
    if not _check_admin_token():
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    return jsonify({'ok': True, **_pedidos.resumen()})


def _notificar_solicitud_admins(usuario, items):
    """Notifica a los administradores (correo de la clínica) que hay una nueva solicitud
    de compra. Best-effort: si el SMTP no está configurado, no rompe nada."""
    try:
        from html import escape
        prods = _compras.listar_productos()
        by_id = {p['id']: p for p in prods}
        filas = ''
        for it in (items or []):
            p = by_id.get(it.get('producto_id'), {})
            filas += (f"<tr><td style='padding:6px 10px'>{escape(p.get('nombre') or '—')}</td>"
                      f"<td style='padding:6px 10px'>{escape(str(it.get('cantidad') or 'Queda poco'))} "
                      f"{escape(p.get('unidad') or '')}</td></tr>")
        html = (f"<p>Solicitada por <b>{escape(usuario.get('nombre') or '')}</b>.</p>"
                f"<table style='border-collapse:collapse'>"
                f"<tr><th style='text-align:left;padding:6px 10px'>Producto</th>"
                f"<th style='text-align:left;padding:6px 10px'>Cantidad sugerida</th></tr>"
                f"{filas}</table>"
                f"<p>Revísala en el sistema de compras → pestaña «Solicitudes».</p>")
        notify._enviar_email_recepcion('🛒 Nueva solicitud de compra',
                                       notify._email_layout('Nueva solicitud de compra', html))
    except Exception as e:
        print('[compras] no se pudo notificar solicitud:', e)


# ── Cargos recurrentes (suscripciones) ──────────────────────────────────────────

@app.route('/api/compras/suscripciones', methods=['GET'])
def compras_suscripciones():
    u, err = _require_compras('recurrentes')
    if err:
        return err
    return jsonify({'ok': True, 'suscripciones': _compras.listar_suscripciones(
        solo_activas=request.args.get('activas') == '1', solo_ambito=_ambito_de(u))})


def _suscripcion_oculta(u, sid):
    """True si el rol inventario pide tocar un cargo recurrente que no puede ver."""
    amb = _ambito_de(u)
    if not amb:
        return False
    return not any(str(s['id']) == str(sid) for s in _compras.listar_suscripciones(solo_ambito=amb))

@app.route('/api/compras/suscripciones', methods=['POST'])
def compras_suscripciones_crear():
    u, err = _require_compras('recurrentes')
    if err:
        return err
    d = request.json or {}
    malo = _destino_oculto(u, d.get('categoria_id'), d.get('proveedor_id'))
    if malo:
        return jsonify({'ok': False, 'error': malo}), 400
    try:
        sid, cid = _compras.crear_suscripcion(d, u['id'])
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    return jsonify({'ok': True, 'id': sid, 'compra_id': cid})

@app.route('/api/compras/suscripciones/actualizar', methods=['POST'])
def compras_suscripciones_actualizar():
    u, err = _require_compras('recurrentes')
    if err:
        return err
    d = request.json or {}
    sid = d.pop('id', None)
    if _suscripcion_oculta(u, sid):
        return jsonify({'ok': False, 'error': 'Cargo no encontrado'}), 404
    malo = _destino_oculto(u, d.get('categoria_id'), d.get('proveedor_id'))
    if malo:
        return jsonify({'ok': False, 'error': malo}), 400
    try:
        _compras.actualizar_suscripcion(sid, d)
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    return jsonify({'ok': True})

@app.route('/api/compras/suscripciones/cortar', methods=['POST'])
def compras_suscripciones_cortar():
    u, err = _require_compras('recurrentes')
    if err:
        return err
    d = request.json or {}
    if _suscripcion_oculta(u, d.get('id')):
        return jsonify({'ok': False, 'error': 'Cargo no encontrado'}), 404
    _compras.cortar_suscripcion(d.get('id'), d.get('fecha_fin'))
    return jsonify({'ok': True})


# ── Naturaleza de una compra y corrección de ítems (admin) ─────────────────────

@app.route('/api/compras/naturaleza', methods=['POST'])
def compras_naturaleza():
    """Marca una compra como gasto / inversión / no-gasto / duplicado. Decide qué entra
    a los totales de gasto (y al margen del panel de KPIs), así que es de admin."""
    _, err = _require_compras('admin')
    if err:
        return err
    d = request.json or {}
    try:
        _compras.marcar_naturaleza(d.get('id'), d.get('naturaleza'), d.get('nota') or '')
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    return jsonify({'ok': True})


@app.route('/api/compras/compras/item', methods=['POST'])
def compras_corregir_item():
    """Corrige cantidad o precio de un ítem ya registrado y recalcula el total."""
    _, err = _require_compras('admin')
    if err:
        return err
    d = request.json or {}
    try:
        res = _compras.corregir_item(d.get('item_id'), d.get('cantidad'), d.get('precio_unitario'))
    except (ValueError, TypeError) as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    return jsonify({'ok': True, **res})


# ── Gastos fijos del mes (admin) ───────────────────────────────────────────────

@app.route('/api/compras/gastos-fijos', methods=['GET'])
def compras_gastos_fijos():
    """La lista de gastos fijos (configuración) + su estado en el mes pedido
    (?periodo=AAAA-MM, por defecto el actual) + los meses atrasados."""
    _, err = _require_compras('admin')
    if err:
        return err
    periodo = request.args.get('periodo') or fechas.hoy_chile().isoformat()[:7]
    try:
        estado = _compras.estado_obligatorios(periodo)
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    return jsonify({'ok': True, 'periodo': periodo[:7], 'estado': estado,
                    'atrasados': _compras.obligatorios_atrasados(),
                    'lista': _compras.listar_obligatorios(incluir_inactivos=True)})


@app.route('/api/compras/gastos-fijos', methods=['POST'])
def compras_gastos_fijos_crear():
    _, err = _require_compras('admin')
    if err:
        return err
    d = request.json or {}
    try:
        oid = _compras.crear_obligatorio(d.get('nombre'), d.get('proveedor_id'),
                                         d.get('categoria_id'), d.get('monto_ref') or 0,
                                         d.get('desde') or '', d.get('notas') or '')
    except (ValueError, TypeError) as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    return jsonify({'ok': True, 'id': oid})


@app.route('/api/compras/gastos-fijos/actualizar', methods=['POST'])
def compras_gastos_fijos_actualizar():
    _, err = _require_compras('admin')
    if err:
        return err
    d = request.json or {}
    try:
        _compras.actualizar_obligatorio(d.pop('id', None), d)
    except (ValueError, TypeError) as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    return jsonify({'ok': True})


@app.route('/api/compras/gastos-fijos/registrar', methods=['POST'])
def compras_gastos_fijos_registrar():
    """Anota el pago de un gasto fijo para un mes (crea la compra sin productos)."""
    u, err = _require_compras('admin')
    if err:
        return err
    d = request.json or {}
    try:
        cid = _compras.registrar_obligatorio(
            d.get('id'), d.get('periodo'), d.get('monto'), fecha=d.get('fecha'),
            forma_pago=d.get('forma_pago'), notas=d.get('notas') or '',
            nro_doc=d.get('nro_doc') or '', usuario_id=u['id'])
    except (ValueError, TypeError) as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    return jsonify({'ok': True, 'compra_id': cid})


@app.route('/api/compras/gastos-fijos/omitir', methods=['POST'])
def compras_gastos_fijos_omitir():
    """«Este mes no hubo» (con nota), o deshacerlo con {deshacer: true}."""
    u, err = _require_compras('admin')
    if err:
        return err
    d = request.json or {}
    try:
        _compras.omitir_obligatorio(d.get('id'), d.get('periodo'), d.get('nota') or '',
                                    usuario_id=u['id'], deshacer=bool(d.get('deshacer')))
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    return jsonify({'ok': True})


# ══════════════════════════════════════════════════════════════════════════════
# REFRESCO AUTOMÁTICO DE PACIENTES (2x/día) + BARRIDO DE CONFIRMACIONES (4 ciclos)
# ══════════════════════════════════════════════════════════════════════════════

_SCHEDULER_INICIADO = False

def _loop_refresco_pacientes():
    import time, pacientes
    primera = True
    while True:
        try:
            cfg = scheduling.load_config()
            if cfg['dentidesk']['enabled']:
                # En el primer ciclo solo construye si la base esta vacia
                # (evita un barrido completo en cada redeploy si ya hay datos).
                if not primera or pacientes.total() == 0:
                    pacientes.construir_desde_agenda(cfg, dias_atras=180, dias_adelante=120)
        except Exception as e:
            print('[refresco pacientes] error:', e)
        # Ficha de Primera Consulta (Google Form): mismo ritmo que el refresco
        # de DentiDesk. Solo suma datos de contacto que falten, nunca pisa.
        # Apagado salvo que FICHA_SHEET_ID este configurado.
        try:
            import fichas
            if fichas.habilitado():
                r = fichas.sincronizar()
                print('[fichas]', {k: r.get(k) for k in ('ok', 'fichas', 'nuevos',
                      'actualizados', 'emails_rellenados') if k in r})
        except Exception as e:
            print('[fichas] error:', e)
        # Barrido incremental del estado clinico del paciente (menu filtrado de
        # la agenda online). Propio try/except: un fallo aca NO debe tumbar el
        # refresco de pacientes ni el de fichas de arriba, que ya corrieron.
        try:
            if cfg['dentidesk']['enabled']:
                r = paciente_estado.barrer(cfg, dias_atras=7)
                print('[paciente-estado]', r)
        except Exception as e:
            print('[paciente-estado] error:', e)
        primera = False
        time.sleep(12 * 3600)  # cada 12 horas

_HORARIOS_CONFIRMACION = ['11:00', '13:30', '17:00', '19:45']  # hora de Chile

def _loop_confirmaciones():
    """Dispara el barrido de confirmaciones a horas fijas (Chile). La 1a corrida
    siembra sin enviar; luego solo envia a citas nuevas (presenciales/telefono)."""
    import time
    ya_corrio = {}
    while True:
        try:
            ahora = fechas.ahora_chile_aware()
            slot = ahora.strftime('%H:%M')
            if slot in _HORARIOS_CONFIRMACION and ya_corrio.get(slot) != ahora.date():
                ya_corrio[slot] = ahora.date()
                cfg = scheduling.load_config()
                if cfg['dentidesk']['enabled']:
                    import confirmaciones
                    r = confirmaciones.barrer_y_confirmar(cfg)
                    print('[confirmaciones]', slot, r)
        except Exception as e:
            print('[confirmaciones] error:', e)
        time.sleep(40)

def _loop_recordatorios():
    """Dispara los 3 recordatorios de WhatsApp (semana/dia/inasistencia), cada
    uno a la hora que tenga configurada en recordatorios_wa (panel admin ->
    pestania WhatsApp). Mismo esqueleto que _loop_confirmaciones: revisa cada
    40s, un solo disparo por (tipo, dia)."""
    import time
    ya_corrio = {}  # {tipo: date}
    while True:
        try:
            ahora = fechas.ahora_chile_aware()
            slot = ahora.strftime('%H:%M')
            cfg_dd = scheduling.load_config()
            if cfg_dd['dentidesk']['enabled']:
                wa_cfg = recordatorios_wa.load_config()
                pasadas = (
                    ('semana', wa_cfg['recordatorio_semana'],
                     lambda: recordatorios_wa.enviar_recordatorios_semana(cfg_dd)),
                    ('dia', wa_cfg['recordatorio_dia'],
                     lambda: recordatorios_wa.enviar_recordatorios_dia(cfg_dd)),
                    ('inasistencia', wa_cfg['inasistencia_reagendar'],
                     lambda: recordatorios_wa.enviar_inasistencias(cfg_dd)),
                )
                for tipo, tipo_cfg, fn in pasadas:
                    if not tipo_cfg.get('activo'):
                        continue
                    if slot == tipo_cfg.get('hora') and ya_corrio.get(tipo) != ahora.date():
                        ya_corrio[tipo] = ahora.date()
                        r = fn()
                        print('[recordatorios]', tipo, slot, r)
        except Exception as e:
            print('[recordatorios] error:', e)
        time.sleep(40)

def _procesar_programados_vencidos(cfg_dd, hoy):
    """Procesa los recordatorios de control programados que ya vencieron
    (recaptacion.pendientes_vencidos). Por cada uno:
      1. Relee la cita en DentiDesk con fecha_cita+id_agenda (dentidesk.info_cita)
         para tomar el TELEFONO FRESCO -- pudo cambiar desde que se programo.
         Si la cita ya no esta ese dia -> omitido.
      2. Vuelve a correr recaptacion.evaluar(rut) -- este es el punto central
         de la feature: el paciente pudo agendar solo en el intertanto
         (ya_tiene_hora) o ya se le mando otro recordatorio (enviado_reciente),
         y mandarle el programado igual seria absurdo. Si bloquea -> omitido
         con el motivo.
      3. Si pasa, envia con notify.enviar_recordatorio_control(); si sale ok,
         marca 'enviado' + recaptacion.marcar_enviado() (mismo registro
         anti-duplicados que el envio manual).
    Los fallos de RED (DentiDesk o el envio del WhatsApp) NO marcan nada --
    el programado sigue 'pendiente' y se reintenta manana (pendientes_vencidos
    lo vuelve a traer porque su fecha_programada ya paso). Dentro del MISMO
    dia no hay reintento infinito porque el loop llamador solo dispara una vez
    por dia (guardia 'ya_corrio')."""
    import pacientes as _pacientes
    stats = {'enviados': 0, 'omitidos': 0, 'con_error': 0}
    for p in recaptacion.pendientes_vencidos(hoy):
        rut = p.get('rut', '')
        id_agenda = p.get('id_agenda', '')
        try:
            fecha_cita = date.fromisoformat((p.get('fecha_cita') or '')[:10])
        except (TypeError, ValueError):
            recaptacion.marcar_programado(p['id'], 'omitido', 'fecha_cita invalida en el registro')
            stats['omitidos'] += 1
            continue

        try:
            cita_raw = dentidesk.info_cita(cfg_dd, id_agenda, fecha_cita)
        except Exception as e:
            print('[recaptacion-programados] error releyendo cita', id_agenda, e)
            stats['con_error'] += 1
            continue  # no se marca nada -- reintenta manana

        if not cita_raw:
            recaptacion.marcar_programado(p['id'], 'omitido', 'la cita de origen ya no existe en DentiDesk')
            stats['omitidos'] += 1
            continue

        telefono = (cita_raw.get('Phone') or '').strip()
        doctor = (cita_raw.get('ProfessionalName') or '').strip() or p.get('doctor', '')
        nombres_raw, _ = _pacientes._split_nombre(cita_raw.get('PatientName', ''))
        nombre = nombres_raw or p.get('nombre') or 'Paciente'

        tel_norm = wa_cloud._normalizar_telefono(telefono)
        if len(tel_norm) != 11 or not tel_norm.startswith('569'):
            recaptacion.marcar_programado(p['id'], 'omitido', 'la cita ya no tiene un celular chileno valido')
            stats['omitidos'] += 1
            continue

        bloqueo = recaptacion.evaluar(rut)
        if bloqueo:
            # Se guarda el 'detalle' (texto legible), NO el 'motivo' (slug
            # interno): este campo lo muestra tal cual la pestania del panel, y
            # "ya_tiene_hora" no le dice nada a quien lo lee. El detalle ademas
            # trae la fecha de la hora que el paciente saco por su cuenta, que
            # es justo el dato que explica por que no se envio.
            recaptacion.marcar_programado(p['id'], 'omitido', bloqueo['detalle'])
            stats['omitidos'] += 1
            continue

        cita_dict = {
            'nombre': nombre,
            'telefono': telefono,
            'doctor_nombre': doctor,
            'fecha_legible': recaptacion.fecha_legible_larga(fecha_cita),
            'fecha': fecha_cita.isoformat(),
            'id_agenda': id_agenda,
            'rut': rut,
        }
        resultado = notify.enviar_recordatorio_control(cita_dict)
        if not resultado.get('ok'):
            print('[recaptacion-programados] fallo al enviar', id_agenda, resultado.get('error'))
            stats['con_error'] += 1
            continue  # no se marca nada -- reintenta manana

        recaptacion.marcar_enviado(rut, id_agenda, doctor, nombre)
        recaptacion.marcar_programado(p['id'], 'enviado')
        stats['enviados'] += 1
    return stats


# Hora tope para procesar programados atrasados (ver la ventana en el loop).
# Pasada esta hora se deja para el dia siguiente: un recordatorio que llega al
# final de la tarde ya no alcanza a ser contestado por recepcion el mismo dia,
# y el paciente que toca "Agendar por WhatsApp" abre una ventana de 24h que
# conviene que empiece con alguien disponible para responderle.
_LIMITE_PROGRAMADOS = '17:00'


def _loop_recaptacion_programados():
    """Dispara los recordatorios de control PROGRAMADOS (recaptacion.programar),
    una vez por dia a la hora 'hora_envio_programados' (panel). Mismo
    esqueleto que _loop_recordatorios (poll 40s, un disparo por dia con
    'ya_corrio'). Se gatilla con el MISMO criterio que _loop_recordatorios
    (cfg_dd['dentidesk']['enabled']): procesar un programado exige releer la
    cita en DentiDesk y volver a evaluar citas_futuras_paciente, que sin
    DentiDesk habilitado no tiene con que trabajar."""
    import time
    ya_corrio = _loop_marca_leer('recaptacion_programados')
    while True:
        try:
            ahora = fechas.ahora_chile_aware()
            slot = ahora.strftime('%H:%M')
            cfg_dd = scheduling.load_config()
            rcfg = recaptacion.load_config()
            hora_cfg = rcfg.get('hora_envio_programados', '10:00')
            # VENTANA, no minuto exacto (a diferencia de _loop_recordatorios):
            # dispara en el primer tick a partir de la hora configurada y hasta
            # _LIMITE_PROGRAMADOS. Con igualdad exacta bastaba que Render
            # reiniciara a las 10:01 para que ese dia no saliera NADA y nadie se
            # enterara. La cota de arriba evita el otro extremo: que tras una
            # caida larga el sistema despierte a media tarde y mande los
            # recordatorios cuando ya nadie alcanza a contestarlos. Si se pierde
            # la ventana completa, no se pierde el envio: pendientes_vencidos()
            # usa <=, asi que el programado sale al dia siguiente.
            if (cfg_dd['dentidesk']['enabled']
                    and hora_cfg <= slot < _LIMITE_PROGRAMADOS
                    and ya_corrio != ahora.date().isoformat()):
                ya_corrio = ahora.date().isoformat()
                _loop_marca_escribir('recaptacion_programados', ya_corrio)
                r = _procesar_programados_vencidos(cfg_dd, ahora.date())
                print('[recaptacion-programados]', slot, r)
        except Exception as e:
            print('[recaptacion-programados] error:', e)
        time.sleep(40)

def _procesar_reagenda_pendientes(cfg_dd, ahora=None):
    """Resuelve los avisos de "quiere reagendar" que ya cumplieron su espera.

    Por cada pendiente vencido se le pregunta a DentiDesk si el paciente YA
    tiene una hora nueva (da lo mismo el canal: online o agendada en el meson,
    ambas viven en la agenda). Si la tiene, el aviso se descarta sin correo --
    ese era justo el ruido que llenaba la bandeja de recepcion. Si no, sale el
    correo.

    Un fallo de red al consultar NO resuelve el pendiente: queda para el
    proximo ciclo. Un fallo al ENVIAR el correo tampoco, asi el aviso no se
    pierde por un problema momentaneo de SMTP."""
    import reagenda_pendientes
    ahora = ahora or fechas.ahora_chile()
    vencidos = reagenda_pendientes.vencidos(ahora=ahora)
    if not vencidos:
        return {'vencidos': 0}

    avisados = ya_agendaron = errores = 0
    for id_agenda, p in vencidos:
        try:
            rut = (p.get('rut') or '').strip()
            if rut:
                # Se EXCLUYE la cita original: sigue vigente (en "Pidio cambiar
                # su hora"), asi que si es futura aparece aca y se veria como
                # si el paciente ya hubiera resuelto, cuando no lo hizo.
                otras = [c for c in dentidesk.citas_futuras_paciente(rut, cfg_dd)
                         if str(c.get('id_agenda') or '') != str(id_agenda)]
                if otras:
                    reagenda_pendientes.resolver(id_agenda, 'ya_agendo')
                    ya_agendaron += 1
                    continue
            notify.avisar_recepcion_quiere_reagendar(
                id_agenda, p.get('telefono', ''), p.get('nombre', ''), p.get('fecha_cita', ''))
            reagenda_pendientes.resolver(id_agenda, 'avisado')
            avisados += 1
        except Exception as e:
            # Se deja pendiente a proposito: se reintenta en el proximo ciclo.
            errores += 1
            print('[reagenda-pendientes] error con la cita', id_agenda, ':', e)
    reagenda_pendientes.podar(ahora=ahora)
    return {'vencidos': len(vencidos), 'avisados': avisados,
            'ya_agendaron': ya_agendaron, 'errores': errores}


def _loop_reagenda_pendientes():
    """Revisa cada minuto si algun "quiere reagendar" ya cumplio su espera.

    A diferencia de los otros loops NO dispara a una hora del dia: la espera es
    de minutos desde que el paciente toco el boton, asi que el ciclo corto es
    el que importa. Sin DentiDesk habilitado no se puede comprobar si el
    paciente agendo, asi que no se procesa nada (los pendientes esperan)."""
    import time
    while True:
        try:
            cfg_dd = scheduling.load_config()
            if cfg_dd['dentidesk']['enabled']:
                r = _procesar_reagenda_pendientes(cfg_dd)
                if r.get('vencidos'):
                    print('[reagenda-pendientes]', r)
        except Exception as e:
            print('[reagenda-pendientes] error:', e)
        # Mismo ciclo de 1 minuto: los mensajes libres de WhatsApp que quedaron
        # retenidos por la ventana anti-inundacion salen apenas vence, aunque no
        # llegue otro evento del webhook. No depende de DentiDesk y nunca lanza.
        mensajes_libres.enviar_vencidos()
        time.sleep(60)


def _procesar_control_dental(cfg_cd, hoy):
    """Barre la agenda y envia (email) los recordatorios de control dental
    vencidos. Mismo criterio que _procesar_programados_vencidos: los fallos
    de RED (SMTP) NO marcan nada -- el paciente sigue con su proximo_envio
    viejo y se reintenta en el proximo barrido, asi un problema de SMTP no le
    come el ciclo de 6 meses al paciente.

    1. control_dental.barrer() -- una sola pasada por la agenda (-7/+45 dias)
       que resuelve inscripciones/bajas/señal de vida para TODA la cartera.
    2. control_dental.pendientes_hoy(hoy) -- ya viene ordenado por
       proximo_envio ASCENDENTE (los mas vencidos primero).
    3. Respeta cfg_cd['max_envios_por_dia'] (anti-oleada): corta ahi y
       LOGUEA cuantos quedaron para mañana (no se silencia).
    4. Por cada uno, control_dental.evaluar(rut) -- si bloquea, NO se envia;
       si el motivo es 'sin_email' se acumula para el aviso agrupado a
       recepcion; si es 'pausado_inactivo' (u otro) se deja el estado tal
       como quedo (evaluar() no muta nada, solo informa).
    5. Si evaluar() no bloquea, se envia con
       notify.enviar_recordatorio_control_dental(); SOLO si 'ok' es True se
       llama a control_dental.marcar_enviado(rut).
    6. Al final, un UNICO aviso agrupado a recepcion con los sin_email
       (nunca uno por paciente).

    Devuelve {'enviados','omitidos','sin_email','pendientes_manana'}."""
    control_dental.barrer(cfg_cd)
    pendientes = control_dental.pendientes_hoy(hoy)

    max_envios = cfg_cd.get('max_envios_por_dia', 30)
    a_procesar = pendientes[:max_envios]
    pendientes_manana = len(pendientes) - len(a_procesar)
    if pendientes_manana > 0:
        print(f'[control-dental] {pendientes_manana} pendiente(s) quedan para '
              f'manana (tope {max_envios}/dia)')

    stats = {'enviados': 0, 'omitidos': 0, 'sin_email': 0, 'pendientes_manana': pendientes_manana}
    sin_email = []
    for p in a_procesar:
        rut = p.get('rut', '')
        bloqueo = control_dental.evaluar(rut, cfg_cd)
        if bloqueo:
            if bloqueo.get('motivo') == 'sin_email':
                sin_email.append(p)
                stats['sin_email'] += 1
            else:
                stats['omitidos'] += 1
            continue

        resultado = notify.enviar_recordatorio_control_dental(p, cfg_cd)
        if not resultado.get('ok'):
            print('[control-dental] fallo al enviar a', _rut_log(rut), resultado.get('error'))
            stats['omitidos'] += 1
            continue  # no se marca nada -- reintenta manana, no consume el ciclo

        control_dental.marcar_enviado(rut)
        stats['enviados'] += 1

    if sin_email:
        notify.avisar_recepcion_control_dental_sin_email(sin_email)

    return stats


def _loop_control_dental():
    """Barrido diario de control dental. Mismo esqueleto que
    _loop_recaptacion_programados, INCLUYENDO el patron de VENTANA
    (hora_envio <= slot < '17:00') en vez de igualdad exacta de minuto: con
    igualdad exacta bastaba que Render reiniciara justo en ese minuto para
    que ese dia no saliera nada y nadie se enterara. Respeta
    cfg_cd['activo'] (False por defecto -- se enciende solo cuando la
    clinica reviso la cartera inscrita por el backfill) y
    cfg_dd['dentidesk']['enabled'] (el barrido necesita leer getAgendaDay)."""
    import time
    ya_corrio = _loop_marca_leer('control_dental')
    while True:
        try:
            ahora = fechas.ahora_chile_aware()
            slot = ahora.strftime('%H:%M')
            cfg_dd = scheduling.load_config()
            cfg_cd = control_dental.load_config()
            hora_cfg = cfg_cd.get('hora_envio', '11:00')
            if (cfg_cd.get('activo')
                    and cfg_dd['dentidesk']['enabled']
                    and hora_cfg <= slot < '17:00'
                    and ya_corrio != ahora.date().isoformat()):
                ya_corrio = ahora.date().isoformat()
                _loop_marca_escribir('control_dental', ya_corrio)
                r = _procesar_control_dental(cfg_cd, ahora.date())
                print('[control-dental]', slot, r)
        except Exception as e:
            print('[control-dental] error:', e)
        time.sleep(40)


def _loop_fotos_finales():
    """Barrido + aviso de collage, una vez al dia al cierre de la jornada.

    Mismo patron de VENTANA que _loop_control_dental (hora_envio <= slot <
    '23:30') en vez de igualdad exacta de minuto: con igualdad exacta bastaba
    que Render reiniciara en ese minuto para perder el dia. La ventana llega
    hasta las 23:30 y no hasta las 17:00 como las otras justamente porque este
    aviso sale DESPUES de la jornada (19:45 por defecto).

    Solo dias habiles: la clinica no atiende sabados (verificado en el backfill
    del datamart), asi que un barrido de fin de semana no encuentra nada nuevo.
    Respeta cfg['activo'] (False por defecto -- se enciende cuando el doctor
    reviso la lista que dejo el backfill) y que DentiDesk este habilitado."""
    import time
    ya_corrio = _loop_marca_leer('fotos_finales')
    while True:
        try:
            ahora = fechas.ahora_chile_aware()
            slot = ahora.strftime('%H:%M')
            cfg_dd = scheduling.load_config()
            cfg_ff = fotos_finales.load_config()
            hora_cfg = cfg_ff.get('hora_envio', '19:45')
            if (cfg_ff.get('activo')
                    and cfg_dd['dentidesk']['enabled']
                    and ahora.isoweekday() <= 5
                    and hora_cfg <= slot < '23:30'
                    and ya_corrio != ahora.date().isoformat()):
                ya_corrio = ahora.date().isoformat()
                _loop_marca_escribir('fotos_finales', ya_corrio)
                r = _procesar_fotos_finales(cfg_ff, ahora.date())
                print('[fotos-finales]', slot, r)
        except Exception as e:
            print('[fotos-finales] error:', e)
        time.sleep(40)


def _loop_seguimiento_pc():
    """Barrido diario del seguimiento de primeras consultas. Mismo patron de
    VENTANA que _loop_control_dental (hora_barrido <= slot < '17:00', una vez al
    dia) -- corre temprano (default 01:00) para que el primer intento del reporte
    de Alberto (02:00) ya tenga datos frescos. Respeta cfg['activo'] y que
    DentiDesk este habilitado (el barrido lee getAgendaDay). NO manda nada: solo
    puebla el registro que despues consume el reporte diario."""
    import time
    ya_corrio = _loop_marca_leer('seguimiento_pc')
    while True:
        try:
            ahora = fechas.ahora_chile_aware()
            slot = ahora.strftime('%H:%M')
            cfg_dd = scheduling.load_config()
            cfg_sp = seguimiento_pc.load_config()
            hora_cfg = cfg_sp.get('hora_barrido', '01:00')
            if (cfg_sp.get('activo')
                    and cfg_dd['dentidesk']['enabled']
                    and hora_cfg <= slot < '17:00'
                    and ya_corrio != ahora.date().isoformat()):
                ya_corrio = ahora.date().isoformat()
                _loop_marca_escribir('seguimiento_pc', ya_corrio)
                r = seguimiento_pc.barrer(cfg_sp)
                print('[seguimiento-pc]', slot, r)
        except Exception as e:
            print('[seguimiento-pc] error:', e)
        time.sleep(40)


# Ventana de la cosecha de KPIs. Corre de madrugada (poco trafico contra DentiDesk) y
# con el patron de VENTANA, no de minuto exacto: si Render reinicia justo a las 03:00,
# con igualdad exacta ese dia no se cosecharia nada y nadie se enteraria.
_KPI_HORA = '03:00'
_KPI_LIMITE = '17:00'
# La proyeccion clinica va unos minutos despues de la cosecha, para que el
# barrido del dia ya este guardado cuando se reconstruyan las tablas.
_CLINICO_HORA = '03:20'


def _loop_kpi_cosecha():
    """Refresca la copia local de la agenda una vez al dia (modulo kpi.py).

    Los 30 dias HACIA ATRAS no son redundancia: el estado de una cita cambia despues
    de la visita (la clinica marca 'Atendido' mas tarde), asi que sin re-mirarlas el
    datamart se quedaria con estados viejos y la tasa de inasistencia saldria mal.
    Los 45 hacia adelante traen la agenda comprometida, que es lo que permite ver la
    ocupacion futura.

    Ademas guarda la disponibilidad de los proximos dias habiles, que es el UNICO
    denominador real para un % de ocupacion — y solo existe hacia adelante, asi que
    si no se captura hoy, se pierde para siempre."""
    import time
    # Las marcas viven en disco (loops_estado.json): un reinicio del servidor no
    # debe relanzar el trabajo pesado del dia. Se comparan como texto ISO.
    ya_corrio = _loop_marca_leer('kpi_cosecha')
    ya_proyecto = _loop_marca_leer('clinico_proyeccion')   # ⚠️ siempre definida
    while True:
        try:
            ahora = fechas.ahora_chile_aware()
            slot = ahora.strftime('%H:%M')
            cfg = scheduling.load_config()
            if (cfg['dentidesk']['enabled']
                    and _KPI_HORA <= slot < _KPI_LIMITE
                    and ya_corrio != ahora.date().isoformat()):
                ya_corrio = ahora.date().isoformat()
                _loop_marca_escribir('kpi_cosecha', ya_corrio)
                with memoria.tarea('kpi-cosecha'):
                    r = kpi.cosechar(cfg)
                print('[kpi-cosecha]', slot, r)
                try:
                    with memoria.tarea('kpi-disponibilidad'):
                        d = kpi.capturar_disponibilidad(cfg)
                    print('[kpi-disponibilidad]', d)
                except Exception as e:
                    # La disponibilidad es un extra: si falla, la cosecha de citas
                    # (que es lo importante) ya quedo guardada.
                    print('[kpi-disponibilidad] error:', e)

            # ⚠️ FUERA del `if dentidesk.enabled` de arriba, y no es un detalle:
            # la proyeccion clinica se alimenta SOLO de los JSON locales y no
            # toca la red. Colgarla de esa condicion la dejaria sin correr —en
            # silencio— por una razon que no tiene nada que ver con ella.
            if _CLINICO_HORA <= slot < _KPI_LIMITE and ya_proyecto != ahora.date().isoformat():
                ya_proyecto = ahora.date().isoformat()
                _loop_marca_escribir('clinico_proyeccion', ya_proyecto)
                try:
                    with memoria.tarea('clinico-proyeccion'):
                        r_cp = clinico.proyectar_todo()
                    print('[clinico-proyeccion]', slot, r_cp)
                except Exception as e:
                    print('[clinico-proyeccion] error:', e)
                # La foto mensual del perfil de pacientes (tendencias). Va despues
                # de la proyeccion para leer lo recien proyectado.
                try:
                    import perfil
                    with memoria.tarea('perfil-snapshot'):
                        r_ps = perfil.guardar_snapshot()
                    print('[perfil-snapshot]', r_ps)
                except Exception as e:
                    print('[perfil-snapshot] error:', e)
        except Exception as e:
            print('[kpi-cosecha] error:', e)
        time.sleep(40)


# Geocodificacion nocturna de direcciones nuevas (OpenStreetMap). Termina antes
# de la proyeccion de las 03:20, que es la que lleva las coordenadas a la base.
_GEO_HORA = '01:00'
_GEO_LIMITE = '03:00'
_GEO_MAX_NOCHE = 800    # ~15 min a 1 consulta por segundo


def _loop_geocodificar():
    """Convierte en coordenadas las direcciones de pacientes nuevos, una vez por
    noche. Sin red hacia nada que no sea Nominatim, y sin RUT (ver
    geocodificar.py). No depende de DentiDesk."""
    import time
    import geocodificar
    ya_corrio = _loop_marca_leer('geocodificar')
    while True:
        try:
            ahora = fechas.ahora_chile_aware()
            slot = ahora.strftime('%H:%M')
            if _GEO_HORA <= slot < _GEO_LIMITE and ya_corrio != ahora.date().isoformat():
                ya_corrio = ahora.date().isoformat()
                _loop_marca_escribir('geocodificar', ya_corrio)
                # Primero las direcciones que recepcion escribio en formularios de
                # seguro (solo donde a la base le falta), para ubicarlas esta noche.
                try:
                    import pacientes
                    print('[direcciones-seguros]', pacientes.direcciones_desde_seguros())
                except Exception as e:
                    print('[direcciones-seguros] error:', e)
                with memoria.tarea('geocodificar'):
                    r_geo = geocodificar.correr(maximo=_GEO_MAX_NOCHE)
                print('[geocodificar]', slot, r_geo)
        except Exception as e:
            print('[geocodificar] error:', e)
        time.sleep(60)


def _loop_reactivacion():
    """Barrido PROFUNDO (~18 meses) de reactivacion de inactivos. A diferencia de
    los otros loops, este NO es diario: es SEMANAL (lunes en la ventana horaria) +
    una PRIMERA corrida automatica si nunca corrio (estado_barrido vacio). Motivo:
    estos pacientes califican por el paso del tiempo, asi que el barrido tiene que
    mirar ~18 meses (una corrida larga, ~400 dias de getAgendaDay) y no vale la
    pena repetirla a diario. Corre AQUI (hilo persistente del scheduler) y NO desde
    un request: en Render/gunicorn un hilo lanzado por un request no sobrevive.
    Respeta cfg['activo'] y DentiDesk habilitado."""
    import time
    ya_corrio_semana = _loop_marca_leer('reactivacion_semana')
    while True:
        try:
            ahora = fechas.ahora_chile_aware()
            cfg_dd = scheduling.load_config()
            cfg_re = reactivacion.load_config()
            if cfg_re.get('activo') and cfg_dd['dentidesk']['enabled']:
                slot = ahora.strftime('%H:%M')
                hora_cfg = cfg_re.get('hora_barrido', '02:00')
                semana = '%d-W%02d' % tuple(ahora.isocalendar()[:2])         # (año, nº de semana ISO)
                nunca_corrio = not reactivacion.estado_barrido()
                slot_semanal = (ahora.weekday() == 0 and hora_cfg <= slot < '06:00'
                                and ya_corrio_semana != semana)
                if nunca_corrio or slot_semanal:
                    ya_corrio_semana = semana
                    _loop_marca_escribir('reactivacion_semana', semana)
                    with memoria.tarea('reactivacion'):
                        r = reactivacion.barrer(cfg_re)
                    print('[reactivacion]', {k: r.get(k) for k in
                                             ('dias_procesados', 'dias_con_citas', 'candidatos', 'errores_scan', 'error')})
        except Exception as e:
            print('[reactivacion] error:', e)
        time.sleep(40)


def _loop_reporte_semanal():
    """Envia el reporte semanal de KPIs los LUNES por la manana (ventana
    08:00-12:00 hora Chile, una vez por semana). Job autonomo del backend (no
    depende de una sesion de Claude, a diferencia del correo diario de
    evoluciones). El barrido clinico es corto (~5 dias) asi que corre bien aca
    en el hilo del scheduler. Env BACKUP-like: no tiene toggle propio; se apaga
    quitando el hilo o con SMTP sin credenciales (no enviaria)."""
    import time
    ya_corrio_semana = _loop_marca_leer('reporte_semanal')
    while True:
        try:
            ahora = fechas.ahora_chile_aware()
            slot = ahora.strftime('%H:%M')
            semana = '%d-W%02d' % tuple(ahora.isocalendar()[:2])
            if ahora.weekday() == 0 and '08:00' <= slot < '12:00' and ya_corrio_semana != semana:
                ya_corrio_semana = semana
                _loop_marca_escribir('reporte_semanal', semana)
                desde, hasta = reporte_semanal.ventana_semana_anterior()
                kpis = reporte_semanal.agregar(desde, hasta)
                enviado = notify.enviar_reporte_semanal(reporte_semanal.asunto(kpis),
                                                        reporte_semanal.render_html(kpis))
                print('[reporte-semanal]', slot, desde.isoformat(), 'a', hasta.isoformat(), 'enviado:', enviado)
        except Exception as e:
            print('[reporte-semanal] error:', e)
        time.sleep(40)


def _destino_tareas():
    return (psq.email_doctor('alberto')
            or os.getenv('REPORTE_SEMANAL_EMAIL', 'alberto@delreal.cl').strip())


def _preparar_tareas_del_dia(hoy, enviar=True):
    """Genera las tareas de hoy, arma la propuesta y (si corresponde) se la manda al
    Dr. Con el envío APAGADO en la configuración se publica directo: la bolsa
    funciona igual sin aprobación."""
    cfg = _tareas.load_config()
    gen = _tareas.generar_dia(hoy)
    prop = _tareas.armar_propuesta(hoy, cfg)
    out = {'generadas': gen, 'n_propuestas': len(prop.get('tareas') or []),
           'estado': prop['estado'], 'correo': None}
    if prop['estado'] in ('aprobada', 'auto'):
        return out
    if not cfg.get('activo'):
        out['estado'] = _tareas.aprobar(hoy, auto=True)['estado']
        return out
    if not enviar:
        return out
    tok = _tareas.crear_token(hoy)
    url_rev = f'{_url_publica()}/tareas/propuesta?token={tok}'
    fecha_txt = f'{_tareas.DIAS_LABEL[hoy.isoweekday()]} {hoy.day}/{hoy.month}'
    r = notify.enviar_propuesta_tareas(_destino_tareas(), fecha_txt, prop,
                                       url_rev, url_rev)
    out['correo'] = r
    if r.get('ok'):
        _tareas.marcar_enviada(hoy)
        out['estado'] = 'enviada'
        tel = os.getenv('WA_TELEFONO_ALBERTO', '').strip()
        if cfg.get('whatsapp') and tel:
            try:
                wa_cloud.enviar_conversacion_general(
                    tel, 'Dr. Alberto',
                    f'la propuesta de tareas de hoy ({out["n_propuestas"]}). Revísela aquí: {url_rev}')
            except Exception as e:
                print('[tareas] WhatsApp de la propuesta falló:', e)
    return out


def _loop_tareas():
    """Tareas para tiempos muertos. El estado vive en la base, no en memoria: un
    reinicio de Render no repite ni pierde nada.
      - días hábiles, de hora_propuesta a 12:00: genera y arma la propuesta si aún no
        existe; si el correo falló, lo reintenta cada 10 min;
      - desde hora_publicar: si el Dr. no aprobó, se publica igual (configurable);
      - lunes desde las 08:00: resumen de la semana anterior, una sola vez."""
    import time
    ultimo_intento = 0
    while True:
        try:
            ahora = fechas.ahora_chile_aware()
            hoy, slot = ahora.date(), ahora.strftime('%H:%M')
            cfg = _tareas.load_config()
            habil = scheduling.es_habil(hoy, scheduling.load_config())
            prop = _tareas.obtener_propuesta(hoy)
            if habil and cfg['hora_propuesta'] <= slot < '12:00':
                falta = (not prop) or (prop['estado'] == 'armada' and cfg.get('activo'))
                if falta and time.time() - ultimo_intento > 600:
                    ultimo_intento = time.time()
                    print('[tareas]', slot, _preparar_tareas_del_dia(hoy))
                    prop = _tareas.obtener_propuesta(hoy)
            if (prop and prop['estado'] in ('armada', 'enviada')
                    and cfg.get('publicar_sin_aprobar') and slot >= cfg['hora_publicar']):
                _tareas.aprobar(hoy, auto=True)
                print('[tareas] propuesta publicada sin aprobación', hoy)
            semana = '%d-W%02d' % tuple(ahora.isocalendar()[:2])
            if (cfg.get('resumen_semanal') and ahora.weekday() == 0 and slot >= '08:00'
                    and cfg.get('ultimo_resumen') != semana):
                lunes = hoy - timedelta(days=7)
                res = _tareas.resumen(lunes, lunes + timedelta(days=6))
                if notify.enviar_resumen_tareas(_destino_tareas(), res).get('ok'):
                    _tareas.save_config({'ultimo_resumen': semana})
                    print('[tareas] resumen semanal enviado', semana)
        except Exception as e:
            print('[tareas] error:', e)
        time.sleep(40)


def _loop_backup():
    """Respaldo diario de los datos a Google Drive. Patron de VENTANA
    (hora_backup <= slot < '06:00', una vez al dia) igual que _loop_control_dental
    -- corre de madrugada, cuando la clinica no opera. No exige DentiDesk (no lo
    usa); solo intenta si hay credenciales de Drive (si no, backup.respaldar deja
    el error registrado y no revienta). Env BACKUP_HORA (default '04:30').

    ⚠️ 04:30 y no 03:30: a las 03:30 todavia podia estar corriendo la proyeccion
    clinica de las 03:20, y las dos juntas pasaban el limite de 512 MB de Render
    (reinicios del 25, 29 y 30-sep y del 15-oct, todos a las 03:30). La marca va en
    disco como la de los KPIs: si un respaldo llegara a tumbar el proceso, al
    reiniciar no se vuelve a intentar en el acto (sin eso se reintentaria en bucle)."""
    import time
    ya_corrio = _loop_marca_leer('backup')
    while True:
        try:
            ahora = fechas.ahora_chile_aware()
            slot = ahora.strftime('%H:%M')
            hora_cfg = os.environ.get('BACKUP_HORA', '04:30')
            if hora_cfg <= slot < '06:00' and ya_corrio != ahora.date().isoformat():
                ya_corrio = ahora.date().isoformat()
                _loop_marca_escribir('backup', ya_corrio)
                with memoria.tarea('backup'):
                    r = backup.respaldar()
                print('[backup]', slot, {k: r.get(k) for k in ('ok', 'nombre', 'archivos', 'subido', 'error')})
        except Exception as e:
            print('[backup] error:', e)
        time.sleep(40)


def _loop_vigilante_respaldos():
    """Una vez al dia (ventana 08:00-12:00) revisa que los dos respaldos no lleven
    4 o mas dias sin hacerse y avisa por correo si es asi. Ver vigilante_respaldos.py.
    Va de manana: DIGITAL1 respalda de 21:00 en adelante, asi que a esa hora ya
    dejo su resumen de anoche."""
    import time
    ya_corrio = _loop_marca_leer('vigilante_respaldos')
    while True:
        try:
            ahora = fechas.ahora_chile_aware()
            slot = ahora.strftime('%H:%M')
            if '08:00' <= slot < '12:00' and ya_corrio != ahora.date().isoformat():
                ya_corrio = ahora.date().isoformat()
                _loop_marca_escribir('vigilante_respaldos', ya_corrio)
                r = vigilante_respaldos.revisar()
                print('[vigilante-respaldos]', slot, r.get('correo'),
                      {k: v.get('dias') for k, v in r['respaldos'].items()})
        except Exception as e:
            print('[vigilante-respaldos] error:', e)
        time.sleep(40)


def _procesar_alerta_consentimientos():
    """Cruza los consentimientos SIN FIRMAR con la agenda de DentiDesk y manda
    UN aviso agrupado a recepcion (nunca uno por paciente).

    Dos bloques, con proposito distinto:
      - HOY: recepcion les pasa la tablet cuando lleguen.
      - MAÑANA (proximo dia habil, asi el viernes avisa de los del lunes):
        todavia se alcanza a reenviarles el link para que lleguen firmando.
    Un paciente que ya aparece en HOY se excluye de MAÑANA para no repetirlo.

    Devuelve (hoy, manana)."""
    hoy_fecha = fechas.hoy_chile()
    hoy = consentimientos.pendientes_con_cita_en(hoy_fecha)
    # Desde MAÑANA en adelante: siguiente_dia_habil() devuelve el mismo dia si
    # ya es habil, asi que hay que partir del dia siguiente.
    manana_fecha = scheduling.siguiente_dia_habil(hoy_fecha + timedelta(days=1))
    manana = consentimientos.pendientes_con_cita_en(manana_fecha)
    ya = {p['consent_id'] for p in hoy}
    manana = [p for p in manana if p['consent_id'] not in ya]
    if hoy or manana:
        notify.avisar_recepcion_consentimientos_pendientes(hoy, manana)
    return hoy, manana


def _loop_alerta_consentimientos():
    """Barrido diario (una vez al dia, ventana 08:30-17:00 hora Chile --
    mismo patron VENTANA que _loop_control_dental, para sobrevivir un
    reinicio de Render que caiga justo en el minuto exacto de disparo).

    08:30 porque la clinica abre a las 9:00: recepcion alcanza a ver la lista
    antes del primer paciente. El tope de las 17:00 se mantiene aunque el
    correo ahora sea del dia: si Render estuvo caido toda la mañana, un aviso
    a media tarde igual sirve para los pacientes que quedan por atender.

    Solo dias habiles: la clinica atiende L-V, y sin esta guarda el sabado
    mandaria un correo sobre el lunes. No hay config propia ni toggle: son 2
    llamadas a la agenda al dia, y siempre es util saberlo."""
    import time
    ya_corrio = _loop_marca_leer('alerta_consentimientos')
    HORA_ENVIO = '08:30'
    while True:
        try:
            ahora = fechas.ahora_chile_aware()
            slot = ahora.strftime('%H:%M')
            cfg_dd = scheduling.load_config()
            if (cfg_dd['dentidesk']['enabled']
                    and ahora.isoweekday() < 6
                    and HORA_ENVIO <= slot < '17:00'
                    and ya_corrio != ahora.date().isoformat()):
                ya_corrio = ahora.date().isoformat()
                _loop_marca_escribir('alerta_consentimientos', ya_corrio)
                hoy, manana = _procesar_alerta_consentimientos()
                print('[alerta-consentimientos]', slot,
                      f'{len(hoy)} hoy, {len(manana)} manana')
        except Exception as e:
            print('[alerta-consentimientos] error:', e)
        time.sleep(40)


def _procesar_nps(cfg_nps, cfg_dd, ahora):
    """Barre las citas ATENDIDAS de ayer y hoy y manda la encuesta de
    satisfaccion (WhatsApp) a las que corresponda. 'ahora' es un datetime con
    tz de Santiago (mismo criterio que _procesar_programados_vencidos).

    Anti-oleada: la primera corrida (nps.esta_sembrado() False) solo marca
    como vistas las citas ya atendidas de ayer/hoy, SIN enviar -- mismo
    criterio que la primera corrida de confirmaciones.barrer_y_confirmar():
    sin esto, encender el sistema mandaria encuestas a cientos de pacientes
    que se atendieron antes de que existiera.

    Timing y ventana: una cita recien atendida espera
    cfg_nps['horas_despues_atencion'] antes de calificar, y solo se envia
    dentro de la ventana horaria configurada -- si termino tarde, el barrido
    de mañana la vuelve a mirar (como 'ayer') y sale en la ventana de la
    mañana. Ninguno de estos dos casos marca 'visto': se reintentan solos en
    el proximo barrido, no hay que reprocesar toda la agenda a mano.

    Devuelve {'ok': True, 'sembrado': True} en la siembra, o
    {'ok': True, 'enviados': N} en corridas normales."""
    import pacientes as _pac
    scfg = cfg_dd
    hoy = ahora.date()
    ayer = hoy - timedelta(days=1)

    if not nps.esta_sembrado():
        for target in (ayer, hoy):
            try:
                citas = dentidesk._get_agenda_day(scfg, target)
            except Exception:
                continue
            for c in citas:
                ida = str(c.get('IdAgenda') or '')
                if not ida:
                    continue
                estado_txt = (c.get('Status') or '').lower()
                if 'atendid' not in estado_txt:
                    continue
                nps.marcar_visto(ida, target.isoformat())
        nps.marcar_sembrado()
        return {'ok': True, 'sembrado': True}

    enviados = 0
    max_envios = cfg_nps.get('max_envios_por_dia', 30)
    dentro_ventana = nps.dentro_de_ventana(cfg_nps, ahora.strftime('%H:%M'))
    tope_alcanzado = False

    # ── Fase 1: overrides 'enviar' forzados a mano desde el F2 ──────────────
    # Se procesan directo del registro (no del scan de la agenda): la cita pudo
    # caer fuera de la ventana ayer/hoy para cuando llega la hora real de
    # enviar. Un 'enviar' salta la elegibilidad por tipo y el cooldown (la
    # asistente manda), pero respeta 'no molestar' (opt-out del paciente) y el
    # timing (horas_despues + ventana). Los datos (telefono/nombre/doctor/hora/
    # duracion) se guardaron al hacer el click, resueltos frescos de DentiDesk.
    for o in nps.overrides_enviar_pendientes():
        if tope_alcanzado:
            break
        ida = str(o.get('id_agenda') or '')
        if not ida:
            continue
        if nps.ya_visto(ida):
            nps.marcar_override(ida, 'enviado')  # ya salio por otra via
            continue
        telefono = (o.get('telefono') or '').strip()
        if not telefono:
            nps.marcar_override(ida, 'omitido')
            continue
        rut = o.get('rut') or ''
        if nps.en_no_molestar(rut):
            nps.marcar_override(ida, 'omitido')
            nps.marcar_visto(ida, o.get('fecha_cita') or hoy.isoformat())
            continue
        # Timing: fin = fecha_cita + hora_cita + duracion. Si no se puede
        # parsear, se considera lista (el override es una decision explicita).
        fin = None
        try:
            f_cita = date.fromisoformat((o.get('fecha_cita') or '')[:10])
            hh, mm = (o.get('hora_cita') or '')[:5].split(':')
            base = datetime(f_cita.year, f_cita.month, f_cita.day,
                             int(hh), int(mm), tzinfo=ahora.tzinfo)
            fin = base + timedelta(minutes=int(o.get('duracion') or 0))
        except (ValueError, TypeError):
            fin = None
        terminada = True
        if fin is not None:
            terminada = (ahora - fin) >= timedelta(hours=cfg_nps.get('horas_despues_atencion', 3))
        if not terminada or not dentro_ventana:
            continue  # aun no -- queda pendiente, se reintenta solo
        if enviados >= max_envios:
            tope_alcanzado = True
            break
        # 'cuando' ({{2}}): dias entre la atencion y hoy. 0->hoy, 1->ayer,
        # 2+->'hace unos dias' (un override viejo aprobado con retraso).
        cuando = 'hoy'
        try:
            fc = date.fromisoformat((o.get('fecha_cita') or '')[:10])
            delta = (hoy - fc).days
            cuando = 'hoy' if delta <= 0 else ('ayer' if delta == 1 else 'hace unos días')
        except (ValueError, TypeError):
            cuando = 'hoy'
        cita = {
            'nombre': o.get('nombre') or 'paciente',
            'telefono': telefono,
            'doctor_nombre': o.get('doctor') or '',
            'id_agenda': ida,
            'fecha': o.get('fecha_cita') or '',
            'cuando': cuando,
            'rut': rut,
        }
        r = notify.enviar_nps(cita)
        if r.get('ok'):
            nps.registrar_envio(rut, ida, cita['doctor_nombre'])
            nps.marcar_visto(ida, o.get('fecha_cita') or hoy.isoformat())
            nps.marcar_override(ida, 'enviado')
            enviados += 1
        else:
            print('[nps] fallo al enviar override a', _rut_log(rut), r.get('error'))
            # queda pendiente -- reintenta en el proximo barrido

    # ── Fase 2: barrido automatico de citas atendidas ──────────────────────
    for target in (ayer, hoy):
        if tope_alcanzado:
            break
        try:
            citas = dentidesk._get_agenda_day(scfg, target)
        except Exception:
            continue
        for c in citas:
            ida = str(c.get('IdAgenda') or '')
            if not ida or nps.ya_visto(ida):
                continue

            estado_txt = (c.get('Status') or '').lower()
            if 'atendid' not in estado_txt:
                continue  # puede atenderse mas tarde -- NO marcar visto

            # Override manual del F2: 'no_enviar' bloquea esta cita para
            # siempre; 'enviar' ya lo maneja la fase 1 (saltar aca para no
            # duplicar ni pisar su timing forzado).
            ov = nps.get_override(ida)
            if ov:
                if ov.get('accion') == 'no_enviar':
                    nps.marcar_visto(ida, target.isoformat())
                    continue
                if ov.get('accion') == 'enviar':
                    continue

            disparo = nps.clasificar_disparo(c.get('Reason'))
            if disparo is None:
                # atendida pero motivo no encuestable -- no reconsiderar
                nps.marcar_visto(ida, target.isoformat())
                continue

            es_hito = (disparo == 'hito')
            if disparo == 'periodico' and not cfg_nps.get('periodico_activo', True):
                nps.marcar_visto(ida, target.isoformat())
                continue

            telefono = (c.get('Phone') or '').strip()
            if not telefono:
                # sin telefono no se puede -- no reintentar
                nps.marcar_visto(ida, target.isoformat())
                continue

            # Timing: hora de termino = inicio (time "HH:MM") + duration min,
            # tz-aware en 'target'. Si no se puede parsear, se trata la cita
            # como ya terminada (no bloquear por un dato faltante).
            terminada = True
            fin = None
            hora_ini = (c.get('time') or '')[:5]
            try:
                hh, mm = hora_ini.split(':')
                base = datetime(target.year, target.month, target.day,
                                 int(hh), int(mm), tzinfo=ahora.tzinfo)
                dur = int(c.get('duration') or 0)
                fin = base + timedelta(minutes=dur)
            except (ValueError, TypeError):
                terminada = True
            if fin is not None:
                terminada = (ahora - fin) >= timedelta(hours=cfg_nps.get('horas_despues_atencion', 3))
            if not terminada:
                continue  # muy pronto -- reintenta en el proximo barrido, sin marcar visto

            if not dentro_ventana:
                continue  # fuera de la ventana -- reintenta (mañana la toma como 'ayer')

            rut = dentidesk.limpiar_rut(str(c.get('PatientDocument') or ''))

            bloqueo = nps.evaluar(rut, es_hito, cfg_nps)
            if bloqueo:
                # evaluado y bloqueado (ej. cooldown) -- no reintentar esta atencion
                nps.marcar_visto(ida, target.isoformat())
                continue

            if enviados >= max_envios:
                print(f'[nps] tope de {max_envios} envios/dia alcanzado, '
                      f'se retoma en el proximo barrido')
                tope_alcanzado = True
                break

            nombres, _ = _pac._split_nombre(c.get('PatientName') or '')
            cita = {
                'nombre': nombres or 'paciente',
                'telefono': telefono,
                'doctor_nombre': (c.get('ProfessionalName') or '').strip(),
                'id_agenda': ida,
                'fecha': target.isoformat(),
                # 'hoy' si la atencion es de hoy, 'ayer' si el envio cae al dia
                # siguiente (atencion de la tarde pasada la ventana) -> {{2}}.
                'cuando': 'hoy' if target == hoy else 'ayer',
                'rut': rut,
            }
            r = notify.enviar_nps(cita)
            if r.get('ok'):
                nps.registrar_envio(rut, ida, cita['doctor_nombre'])
                nps.marcar_visto(ida, target.isoformat())
                enviados += 1
            else:
                print('[nps] fallo al enviar a', _rut_log(rut), r.get('error'))
                # no se marca visto -- reintenta en el proximo barrido

    return {'ok': True, 'enviados': enviados}


def _loop_nps():
    """Encuestas de satisfaccion: a diferencia de control dental/recordatorios
    (un disparo diario), este loop corre VARIAS VECES AL DIA dentro de la
    ventana horaria configurada (una cita recien atendida a las 11:20 no
    tiene por que esperar hasta mañana para calificar). Se espacia con
    'ultima_corrida' (>= 30 min entre corridas) para no barrer la agenda en
    cada poll de 40s."""
    import time
    ultima_corrida = None
    while True:
        try:
            ahora = fechas.ahora_chile_aware()
            slot = ahora.strftime('%H:%M')
            cfg_nps = nps.load_config()
            cfg_dd = scheduling.load_config()
            if (cfg_nps.get('activo')
                    and cfg_dd['dentidesk']['enabled']
                    and nps.dentro_de_ventana(cfg_nps, slot)
                    and (ultima_corrida is None
                         or (ahora - ultima_corrida) >= timedelta(minutes=30))):
                ultima_corrida = ahora
                r = _procesar_nps(cfg_nps, cfg_dd, ahora)
                print('[nps]', slot, r)
        except Exception as e:
            print('[nps] error:', e)
        time.sleep(40)


def _loop_calentador():
    """Mantiene tibio el cache de disponibilidad: cada ~20 min refresca los
    slots libres de cada doctor para los proximos ~15 dias habiles (mas la
    agenda de cada dia, compartida). Espaciado ~0.5s entre llamadas para no
    saturar DentiDesk. Con esto, la primera consulta de cualquier paciente
    sale del cache (~0.2s) en vez de pagar el frio (~4-15s). La primera pasada
    corre apenas arranca el servicio (tras 20s de gracia para el boot)."""
    import time
    time.sleep(20)
    while True:
        try:
            cfg_dd = scheduling.load_config()
            if cfg_dd['dentidesk']['enabled']:
                # 21 dias habiles (~1 mes): cubre tambien a los doctores con pocos
                # dias, cuyo escaneo con min_dias llega mas alla del dia 15.
                dias = scheduling.dias_habiles_ventana(fechas.hoy_chile(), cfg_dd)[:21]
                docs = [k for k, v in cfg_dd['doctores'].items()
                        if not k.startswith('_') and isinstance(v, dict)]
                t0 = datetime.now()
                # 1) Primero la AGENDA de todos los dias que mira el aviso "ya tienes
                # una hora" (citas_futuras_paciente, 45 dias corridos): son ~33
                # llamadas y quedan listas en menos de un minuto. Antes la agenda se
                # pedia en la misma vuelta que los slots de cada doctor, asi que tras
                # un reinicio pasaban ~3,5 min con dias en frio y el primer paciente
                # en escribir su RUT esperaba 8-9 s (medido el 2026-10-07) mientras
                # el resto del servidor quedaba trabado detras.
                hoy_cl = fechas.hoy_chile()
                agenda_dias = [hoy_cl + timedelta(days=k)
                               for k in range(0, dentidesk.CITAS_FUTURAS_DIAS + 1)]
                agenda_dias = sorted({d for d in agenda_dias if d.weekday() < 5} | set(dias))
                for d in agenda_dias:
                    try:
                        dentidesk._get_agenda_day(cfg_dd, d, force=True)
                    except Exception:
                        pass
                    time.sleep(0.5)
                # 2) Despues los slots libres de cada doctor (lo mas largo).
                for d in dias:
                    for doc in docs:
                        try:
                            _slots15_dia(doc, d, cfg_dd, force=True)
                        except Exception:
                            pass
                        time.sleep(0.5)
                print(f'[calentador] pasada completa: {len(dias)} dias x {len(docs)} doctores '
                      f'en {(datetime.now() - t0).seconds}s')
        except Exception as e:
            print('[calentador] error:', e)
        time.sleep(20 * 60)

def _loop_memoria():
    """Cada 5 minutos devuelve al sistema la memoria que el proceso ya libero
    (ver memoria.py: sin esto el consumo sube en escalones que nunca bajan, hasta
    pasar los 512 MB de Render). Cuesta milisegundos."""
    import time
    while True:
        try:
            memoria.liberar()
        except Exception as e:
            print('[memoria] error:', e)
        time.sleep(5 * 60)


def _loop_recurrentes():
    """Barrido diario de cargos recurrentes (compras.suscripciones): a las 09:00 hora
    Chile revisa cuáles ya llegaron a su día de cobro este mes y genera la compra sola
    (compras.generar_recurrentes_pendientes ya evita duplicar: una vez por mes por
    suscripción). Independiente de DentiDesk — corre siempre que el scheduler esté
    activo. Mismo esqueleto que _loop_confirmaciones (poll cada 60s, un disparo/día)."""
    import time
    ya_corrio = _loop_marca_leer('recurrentes')
    while True:
        try:
            ahora = fechas.ahora_chile_aware()
            if ahora.strftime('%H:%M') == '09:00' and ya_corrio != ahora.date().isoformat():
                ya_corrio = ahora.date().isoformat()
                _loop_marca_escribir('recurrentes', ya_corrio)
                import compras as _c
                gen = _c.generar_recurrentes_pendientes()
                if gen:
                    print('[recurrentes]', len(gen), 'cargo(s) generado(s):', gen)
        except Exception as e:
            print('[recurrentes] error:', e)
        time.sleep(60)

def _iniciar_scheduler():
    """Arranca el refresco de pacientes + el barrido de confirmaciones en segundo
    plano. Activo en Render (o si se define RUN_PATIENT_SYNC=true). En local no
    corre salvo que se pida explicitamente."""
    global _SCHEDULER_INICIADO, _SCHEDULER_PID
    with _SCHEDULER_LOCK:
        if _SCHEDULER_INICIADO:
            return
        activar = bool(os.environ.get('RENDER')) or \
            os.environ.get('RUN_PATIENT_SYNC', '').strip().lower() in ('1', 'true', 'yes', 'on')
        if not activar:
            return
        _SCHEDULER_INICIADO = True
        _SCHEDULER_PID = os.getpid()
    import threading
    threading.Thread(target=_loop_refresco_pacientes, daemon=True).start()
    threading.Thread(target=_loop_confirmaciones, daemon=True).start()
    threading.Thread(target=_loop_recordatorios, daemon=True).start()
    threading.Thread(target=_loop_recaptacion_programados, daemon=True).start()
    threading.Thread(target=_loop_reagenda_pendientes, daemon=True).start()
    threading.Thread(target=_loop_calentador, daemon=True).start()
    threading.Thread(target=_loop_recurrentes, daemon=True).start()
    threading.Thread(target=_loop_control_dental, daemon=True).start()
    threading.Thread(target=_loop_seguimiento_pc, daemon=True).start()
    threading.Thread(target=_loop_fotos_finales, daemon=True).start()
    threading.Thread(target=_loop_reactivacion, daemon=True).start()
    threading.Thread(target=_loop_reporte_semanal, daemon=True).start()
    threading.Thread(target=_loop_kpi_cosecha, daemon=True).start()
    threading.Thread(target=_loop_geocodificar, daemon=True).start()
    threading.Thread(target=_loop_backup, daemon=True).start()
    threading.Thread(target=_loop_tareas, daemon=True).start()
    threading.Thread(target=_loop_vigilante_respaldos, daemon=True).start()
    threading.Thread(target=_loop_nps, daemon=True).start()
    threading.Thread(target=_loop_alerta_consentimientos, daemon=True).start()
    threading.Thread(target=_loop_memoria, daemon=True).start()
    print('[refresco pacientes] scheduler iniciado (cada 12h)')
    print('[recordatorios] scheduler iniciado (semana/dia/inasistencia, horas configurables en el panel)')
    print('[recaptacion-programados] scheduler iniciado (hora configurable en el panel)')
    print('[confirmaciones] scheduler iniciado (11:00, 13:30, 17:00, 19:45)')
    print('[calentador] scheduler iniciado (disponibilidad, cada 20 min)')
    print('[recurrentes] scheduler iniciado (barrido diario 09:00, cargos recurrentes)')
    print('[nps] scheduler iniciado (encuestas de satisfaccion, ventana configurable en el panel)')
    print('[alerta-consentimientos] scheduler iniciado (barrido diario 09:30, aviso a recepcion)')
    print('[fotos-finales] scheduler iniciado (aviso de collage post-tratamiento, 19:45)')

# ⚠️ El scheduler arranca con la PRIMERA SOLICITUD que atiende este proceso, nunca
# al importar el modulo. Render arranca gunicorn con `--preload` (va en su
# GUNICORN_CMD_ARGS por defecto): el proceso maestro importa la app y despues se
# copia (fork) en el worker que atiende. Arrancando al importar, los ~20 hilos
# vivian en el MAESTRO, que no atiende a nadie, y el worker nacia como copia con
# los candados que esos hilos tenian tomados en ese instante (el de importar una
# libreria, el de SQLite...) y sin nadie que los soltara. Lo que se vio el
# 2026-10-15: el respaldo lanzado desde el panel colgado para siempre importando la
# libreria de Google, el calentador entibiando la agenda del proceso que no atiende
# pacientes, y la app entera dos veces en memoria. El maestro no recibe
# solicitudes, asi que con esto los hilos viven solo en el worker.
_SCHEDULER_LOCK = _threading.Lock()
_SCHEDULER_PID = None


@app.before_request
def _arrancar_scheduler_en_este_proceso():
    if not _SCHEDULER_INICIADO:
        _iniciar_scheduler()


if __name__ == '__main__':
    port = int(os.environ.get('PORT', '5001'))
    print("\nPanel de administracion iniciado")
    print(f"Abre tu navegador en: http://localhost:{port}\n")
    app.run(port=port, debug=False)
