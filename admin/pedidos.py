"""
pedidos.py - De "hay que comprar esto" a un pedido listo para confirmar (2026-12-23).

Vive encima de compras.py (misma base, misma tabla `pendientes_compra`) y agrega:

  - Leer una lista pegada desde el chat «Insumos» y proponer a qué producto del
    catálogo corresponde cada línea (`interpretar`). Nunca crea nada solo.
  - Seguimiento: pendiente -> pedido -> comprado, y vuelta atrás (`marcar_pedido`,
    `volver_a_pendiente`, `marcar_llegado`).
  - Agrupar lo pendiente por proveedor con el correo o el carrito armado (`tablero`).
  - La sección «Compras pendientes» del correo diario del Dr. Alberto (`resumen_html`).
  - «Pedir insumos»: el catálogo que ve quien pide, sus pedidos y lo que no está en la
    lista (`catalogo`, `mios`, `pedir_libre`). Reemplaza al chat.

⚠️ Este módulo NO envía correos a proveedores ni paga: deja todo armado para que una
persona lo confirme.
"""

import difflib
import math
import re
import unicodedata
from datetime import date, timedelta
from html import escape
from urllib.parse import parse_qs, urlsplit, urlunsplit

import compras
import notify

# Datos con que los proveedores emiten la factura.
FACTURACION = ('Clínica de Ortodoncia Cristián Richard Ltda.', '79.609.080-4', 'Ortodoncia')
URL_SITIO = 'https://ortodonciarichard.onrender.com/compras'
DIAS_COMPRADOS = 30          # cuánto se muestra lo ya comprado en el seguimiento
DIAS_PEDIDO_ATRASADO = 10    # un pedido sin llegar después de esto se destaca
DIAS_MIS_PEDIDOS = 60        # hasta cuándo ve cada persona lo que pidió
MAX_LINEAS = 80              # tope de una lista pegada
MAX_FILAS_CORREO = 25


# ══════════════════════════════════════════════════════════════════════════════
# LEER LA LISTA DEL CHAT
# ══════════════════════════════════════════════════════════════════════════════

_RUIDO = re.compile(
    r'\b(por\s+favor|porfa(vor)?|gracias|buen[oa]s?\s+(d[ií]as|tardes|noches)|hola|'
    r'comprar|necesito|necesitamos|se\s+necesitan?|hay\s+que|falta[n]?|dra?\.?(?=\s|,|$)|'
    r'esto|si\s+pueden\s+ser|saqu[eé]\s+la\s+[uú]ltima\s+hoy)\b', re.I)
_HORA = re.compile(r'\b\d{1,2}:\d{2}\b')
_FECHA_SOLA = re.compile(
    r'^(hoy|ayer|(lunes|martes|mi[eé]rcoles|jueves|viernes|s[aá]bado|domingo)\b.*)$', re.I)
_UI = re.compile(r'^(responder|\d+\s+respuestas?|editado|visto.*|👍.*|\d{1,2})$', re.I)
_QUEDAN = re.compile(r'\bquedan?\s+(\d+)(?:\s+(?:paquetes?|cajas?|botellas?|unidades))?'
                     r'(?:\s+de\b)?(?:\s+en\s+stock)?', re.I)
_VACIAS = {'de', 'del', 'para', 'por', 'el', 'la', 'los', 'las', 'y', 'e', 'o', 'con',
           'en', 'un', 'una', 'a', 'al', 'c'}


def _plano(s):
    s = unicodedata.normalize('NFD', (s or '').lower())
    return ''.join(c for c in s if unicodedata.category(c) != 'Mn')


def _tokens(s):
    """Palabras comparables: sin tildes, plurales recortados, 4,8 == 4.8."""
    s = re.sub(r'(?<=\d),(?=\d)', '.', _plano(s))
    out = []
    for t in re.findall(r'\d+(?:\.\d+)?(?:x\d+(?:\.\d+)?)?|[a-z]+', s):
        if t in _VACIAS:
            continue
        if t.isalpha() and len(t) > 4:
            t = t[:-2] if t.endswith('es') and t[-3] not in 'aeiou' else t.rstrip('s')
        out.append(t)
    return out


def _es_medida(t):
    return t[0].isdigit()


def _sim(q, t):
    if q == t:
        return 1.0
    if _es_medida(q) or _es_medida(t):
        return 0.0                       # una medida es igual o no es
    if abs(len(q) - len(t)) > 3:
        return 0.9 if len(q) >= 3 and len(t) >= 3 and (t.startswith(q) or q.startswith(t)) else 0.0
    if len(q) >= 3 and (t.startswith(q) or (len(t) >= 3 and q.startswith(t))):
        return 0.9
    r = difflib.SequenceMatcher(None, q, t).ratio()
    return r if r >= 0.8 else 0.0


class _Catalogo:
    def __init__(self, productos):
        self.prods = [(p, set(_tokens(p['nombre']))) for p in productos]
        # «mini tornillos» y «minitornillos» tienen que ser lo mismo.
        for p, toks in self.prods:
            seq = [t for t in _tokens(p['nombre']) if t.isalpha()]
            toks |= {a + b for a, b in zip(seq, seq[1:]) if len(a) <= 5}
        self.df = {}
        for _, toks in self.prods:
            for t in toks:
                self.df[t] = self.df.get(t, 0) + 1

    def buscar(self, texto, n=4):
        q = _tokens(texto)
        alfa = [t for t in q if t.isalpha()]
        if not alfa:
            return []
        unidos = {a + b: (a, b) for a, b in zip(q, q[1:])
                  if a.isalpha() and b.isalpha() and a + b in self.df}
        for junto, (a, b) in unidos.items():
            q = [t for t in q if t not in (a, b)] + [junto]
        N = max(1, len(self.prods))
        # Por cada palabra buscada, qué palabras del catálogo se le parecen.
        parec, peso = {}, {}
        for t in set(q):
            parec[t] = {v: s for v in self.df if (s := _sim(t, v)) > 0}
            df = sum(self.df[v] for v in parec[t])
            peso[t] = 1 + math.log((N + 1) / (df + 1)) if df else 3.0
        total = sum(peso.values())
        res = []
        for p, toks in self.prods:
            pts, alguna = 0.0, False
            usados = set()
            for t, w in peso.items():
                mejor = max(((parec[t][v], v) for v in toks if v in parec[t]), default=None)
                if mejor:
                    pts += w * mejor[0]
                    usados.add(mejor[1])
                    alguna = alguna or not _es_medida(t)
            if not alguna:
                continue
            score = 0.9 * pts / total + 0.1 * len(usados) / max(1, len(toks))
            if score >= 0.3:
                res.append((round(score, 3), p))
        res.sort(key=lambda x: (-x[0], x[1]['nombre']))
        return [{'id': p['id'], 'nombre': p['nombre'], 'unidad': p['unidad'],
                 'stock_actual': p['stock_actual'], 'parecido': s} for s, p in res[:n]]


def _cantidad(txt):
    """(cantidad|None, texto sin la cantidad). Solo números que claramente son una
    cantidad: «(35)», «30 bioindicadores», «limas de uñas 30». «Niti 018», «Tubos 7
    superiores» o «16x16» son medidas y se dejan tranquilos."""
    m = re.search(r'\((\d{1,4})\s*(?:u(?:nidades)?\.?)?\)', txt)
    if m:
        return int(m.group(1)), (txt[:m.start()] + ' ' + txt[m.end():]).strip()
    m = re.match(r'([1-9]\d{0,3})\s+(?=[^\W\d])(?!mm\b|ml\b|cc\b|cm\b)', txt)
    if m:
        return int(m.group(1)), txt[m.end():].strip()
    m = re.search(r'(?<=[^\W\d])\s+([1-9]\d{0,3})$', txt)
    if m:
        return int(m.group(1)), txt[:m.start()].strip()
    return None, txt


def _separar(texto):
    """Líneas útiles de lo pegado, sin nombres, fechas ni horas del chat."""
    crudas = [re.sub(r'\s+', ' ', l).strip(' \t•-*·') for l in (texto or '').splitlines()]
    crudas = [l for l in crudas if l]
    # «alcohol isopropílico, láminas plus» son dos; «4,8» y «22 sept, 9:30» no se tocan.
    crudas = [x for l in crudas for x in ([l] if _HORA.search(l) or _FECHA_SOLA.match(l)
                                          else re.split(r'\s*[,;]\s+', l)) if x]
    out = []
    for i, l in enumerate(crudas):
        sig = crudas[i + 1] if i + 1 < len(crudas) else ''
        if _HORA.search(l) or _FECHA_SOLA.match(l) or _UI.match(l):
            continue
        if _HORA.search(sig) and len(sig) <= 30:      # el nombre va justo antes de la hora
            continue
        m = re.search(r'\bsuperior(es)?\s+(?:e|y)\s+inferior(es)?\b', l, re.I)
        if m:                                          # son dos productos distintos
            for lado in ('superior', 'inferior'):
                out.append((l[:m.start()] + lado + l[m.end():]).strip())
        else:
            out.append(l)
    return out


def interpretar(texto):
    """Cada línea de una lista pegada, con los productos del catálogo que se le parecen.
    `producto_id` viene puesto solo si el parecido es alto; igual lo confirma la persona."""
    lineas = _separar(texto)
    if len(lineas) > MAX_LINEAS:
        raise ValueError(f'Son demasiadas líneas: pega hasta {MAX_LINEAS} a la vez')
    cat = _Catalogo(compras.listar_productos())
    activos = {p['producto_id']: p['estado'] for p in _filas(('pendiente', 'pedido'))}
    out = []
    for l in lineas:
        aviso = ''
        m = _QUEDAN.search(l)
        buscado = l
        if m:
            aviso = f'Avisa que quedan {m.group(1)}'
            buscado = (l[:m.start()] + ' ' + l[m.end():]).strip()
        buscado = re.sub(r'\s+', ' ', _RUIDO.sub(' ', buscado)).strip(' ,.;:')
        cant, buscado = _cantidad(buscado)
        if not re.search(r'[^\W\d]{3,}', buscado):
            # «Quedan 5 paquetes» solo habla de la línea anterior.
            if m and out and not out[-1]['aviso']:
                out[-1]['aviso'] = aviso
            continue
        cands = cat.buscar(buscado)
        for c in cands:
            c['estado'] = activos.get(c['id'])
        sugerido = None
        if cands and cands[0]['parecido'] >= 0.8 and (
                len(cands) == 1 or cands[0]['parecido'] - cands[1]['parecido'] >= 0.03):
            sugerido = cands[0]['id']
        out.append({'texto': l, 'buscado': buscado, 'cantidad': cant, 'aviso': aviso,
                    'candidatos': cands, 'producto_id': sugerido})
    return out


# ══════════════════════════════════════════════════════════════════════════════
# SEGUIMIENTO
# ══════════════════════════════════════════════════════════════════════════════

def _ahora():
    return compras.ahora_cl().isoformat(timespec='seconds')


def _filas(estados, desde=None):
    con = compras._conn()
    try:
        q = ('SELECT pc.*, p.nombre AS producto_nombre, p.unidad, p.marca, p.stock_actual, '
             'p.stock_minimo, u.nombre AS solicitante '
             'FROM pendientes_compra pc JOIN productos p ON p.id=pc.producto_id '
             'LEFT JOIN usuarios u ON u.id=pc.solicitado_por '
             f'WHERE pc.estado IN ({",".join("?" * len(estados))})')
        vals = list(estados)
        if desde:
            q += ' AND substr(pc.resuelto,1,10)>=?'
            vals.append(desde)
        filas = compras._rows(con.execute(q + ' ORDER BY pc.creado, pc.id', vals))
        quien = {}
        for r in con.execute(
                'SELECT l.*, u.nombre FROM pedidos_personas l JOIN pendientes_compra pc ON pc.id=l.pendiente_id '
                'LEFT JOIN usuarios u ON u.id=l.usuario_id '
                f'WHERE l.anulado=0 AND pc.estado IN ({",".join("?" * len(estados))}) ORDER BY l.id',
                list(estados)):
            quien.setdefault(r['pendiente_id'], []).append(
                {k: r[k] for k in ('id', 'nombre', 'cantidad', 'urgente', 'nota', 'texto', 'creado')}
                | {'foto': bool(r['foto'])})
        for f in filas:
            f['personas'] = quien.get(f['id'], [])
            f['urgente'] = any(p['urgente'] for p in f['personas'])
        return filas
    finally:
        con.close()


def ya_pedidos(producto_ids):
    """Productos que ya van en camino (no se vuelven a pedir por accidente)."""
    ids = {str(i) for i in producto_ids}
    return [{'producto': p['producto_nombre'], 'pedido_en': (p['pedido_en'] or '')[:10]}
            for p in _filas(('pedido',)) if str(p['producto_id']) in ids]


def _en_clp(item):
    return round(item['precio_unitario'] * ((item['tipo_cambio'] or 1) if item['moneda'] != 'CLP' else 1))


def _dias(fecha, hoy):
    try:
        return (hoy - date.fromisoformat((fecha or '')[:10])).days
    except ValueError:
        return 0


def _enriquecer(filas):
    """Agrega proveedor, precio de referencia y enlace. El proveedor es el elegido a mano
    o, si no, el de la última compra. ⚠️ Los confidenciales nunca aparecen acá: esta
    pantalla la ve el rol Inventario y va en un correo."""
    if not filas:
        return filas
    pids = sorted({f['producto_id'] for f in filas})
    marcas = ','.join('?' * len(pids))
    filtro, extra = compras._filtro_visible('operacion')
    con = compras._conn()
    try:
        provs = {r['id']: dict(r) for r in con.execute(
            'SELECT * FROM proveedores WHERE archivado=0 AND COALESCE(confidencial,0)=0')}
        ult = {}
        for r in con.execute(
                'SELECT i.producto_id, i.precio_unitario, i.marca, c.fecha, c.proveedor_id, '
                'c.moneda, c.tipo_cambio FROM compra_items i JOIN compras c ON c.id=i.compra_id '
                'LEFT JOIN proveedores pr ON pr.id=c.proveedor_id '
                'LEFT JOIN categorias cat ON cat.id=c.categoria_id '
                f'WHERE i.producto_id IN ({marcas})' + filtro + ' ORDER BY c.fecha, c.id',
                pids + extra):
            ult.setdefault(r['producto_id'], []).append(dict(r))
        enl = {(r['producto_id'], r['proveedor_id']): dict(r) for r in con.execute(
            f'SELECT * FROM producto_proveedor WHERE producto_id IN ({marcas})', pids)}
    finally:
        con.close()
    hoy = compras.ahora_cl().date()
    for f in filas:
        hist = ult.get(f['producto_id'], [])
        pid = f.get('proveedor_id') if f.get('proveedor_id') in provs else None
        f['proveedor_sugerido'] = pid is None
        if pid is None:
            pid = next((h['proveedor_id'] for h in reversed(hist) if h['proveedor_id'] in provs), None)
        f['proveedor_id'] = pid
        f['proveedor'] = provs[pid]['nombre'] if pid else None
        # El precio de ESE proveedor si existe; si no, el último de cualquiera.
        ref = next((h for h in reversed(hist) if h['proveedor_id'] == pid), None) or \
            (hist[-1] if hist else None)
        f['precio_ref'] = _en_clp(ref) if ref and ref['precio_unitario'] else None
        f['precio_fecha'] = ref['fecha'] if f['precio_ref'] else None
        e = enl.get((f['producto_id'], pid)) or {}
        f['url'], f['codigo'] = e.get('url') or '', e.get('codigo') or ''
        base = f['pedido_en'] if f['estado'] == 'pedido' else f['creado']
        f['dias'] = _dias(base, hoy)
        f['atrasado'] = f['estado'] == 'pedido' and f['dias'] >= DIAS_PEDIDO_ATRASADO
    return filas


def _url_ok(url):
    url = (url or '').strip()
    if not url:
        return ''
    if '://' not in url:
        url = 'https://' + url
    p = urlsplit(url)
    if p.scheme not in ('http', 'https') or '.' not in (p.hostname or '') or ' ' in url:
        raise ValueError('El enlace no parece una dirección web válida')
    return url


def editar(pend_id, campos):
    """Cambia cantidad, nota, proveedor, o el enlace/código con que ese proveedor vende
    el producto. El enlace queda guardado para los pedidos siguientes."""
    con = compras._conn()
    try:
        r = con.execute('SELECT * FROM pendientes_compra WHERE id=?', (pend_id,)).fetchone()
        if not r or r['estado'] not in ('pendiente', 'pedido'):
            raise ValueError('Esa solicitud ya no está activa')
        prov = r['proveedor_id']
        if 'proveedor_id' in campos:
            prov = int(campos['proveedor_id']) if campos['proveedor_id'] else None
            if prov and not con.execute('SELECT 1 FROM proveedores WHERE id=? AND archivado=0 AND '
                                        'COALESCE(confidencial,0)=0', (prov,)).fetchone():
                raise ValueError('Proveedor no encontrado')
            con.execute('UPDATE pendientes_compra SET proveedor_id=? WHERE id=?', (prov, pend_id))
        if 'cantidad' in campos:
            cant = float(campos['cantidad'] or 0)
            if not (0 < cant < 1e6):
                raise ValueError('La cantidad tiene que ser mayor que cero')
            con.execute('UPDATE pendientes_compra SET cantidad_sugerida=?, sin_cantidad=0 WHERE id=?',
                        (cant, pend_id))
        if 'nota' in campos:
            con.execute('UPDATE pendientes_compra SET nota=? WHERE id=?',
                        (compras._norm(campos['nota'])[:300], pend_id))
        if 'url' in campos or 'codigo' in campos:
            if not prov:
                raise ValueError('Elige primero el proveedor')
            con.execute('INSERT INTO producto_proveedor(producto_id,proveedor_id,url,codigo) '
                        'VALUES(?,?,?,?) ON CONFLICT(producto_id,proveedor_id) DO UPDATE SET '
                        'url=excluded.url, codigo=excluded.codigo',
                        (r['producto_id'], prov, _url_ok(campos.get('url')),
                         compras._norm(campos.get('codigo'))[:60]))
        con.commit()
    finally:
        con.close()


def marcar_pedido(ids, usuario_id=None):
    """pendiente -> pedido. Guarda a qué proveedor se pidió. Devuelve cuántos cambió."""
    ids = {int(i) for i in ids or []}
    filas = [f for f in _enriquecer(_filas(('pendiente',))) if f['id'] in ids]
    if not filas:
        raise ValueError('No hay productos pendientes que marcar')
    ahora = _ahora()
    con = compras._conn()
    try:
        for f in filas:
            con.execute("UPDATE pendientes_compra SET estado='pedido', pedido_en=?, pedido_por=?, "
                        "proveedor_id=? WHERE id=? AND estado='pendiente'",
                        (ahora, usuario_id, f['proveedor_id'], f['id']))
        con.commit()
        return len(filas)
    finally:
        con.close()


def volver_a_pendiente(pend_id):
    """Deshace: lo pedido, comprado o quitado vuelve a estar por comprar. No toca la
    compra registrada ni el stock."""
    con = compras._conn()
    try:
        con.execute('BEGIN IMMEDIATE')
        r = con.execute('SELECT * FROM pendientes_compra WHERE id=?', (pend_id,)).fetchone()
        if not r:
            raise ValueError('Solicitud no encontrada')
        if con.execute("SELECT 1 FROM pendientes_compra WHERE producto_id=? AND id<>? "
                       "AND estado IN ('pendiente','pedido')", (r['producto_id'], r['id'])).fetchone():
            raise ValueError('Ese producto ya tiene otra solicitud activa')
        con.execute("UPDATE pendientes_compra SET estado='pendiente', resuelto=NULL, compra_id=NULL, "
                    "pedido_en=NULL, pedido_por=NULL WHERE id=?", (r['id'],))
        con.commit()
    finally:
        con.close()


def marcar_llegado(pend_id):
    """Cierra la solicitud sin registrar la compra. ⚠️ No suma stock ni gasto."""
    con = compras._conn()
    try:
        cur = con.execute("UPDATE pendientes_compra SET estado='comprado', resuelto=? "
                          "WHERE id=? AND estado IN ('pendiente','pedido')", (_ahora(), pend_id))
        if not cur.rowcount:
            raise ValueError('Esa solicitud ya no está activa')
        con.commit()
    finally:
        con.close()


# ══════════════════════════════════════════════════════════════════════════════
# PEDIR INSUMOS: lo que usa cada persona, sin pasar por el chat
# ══════════════════════════════════════════════════════════════════════════════

def catalogo(con_precios=False):
    """El catálogo para elegir, con la última compra de cada insumo y si ya está pedido.
    ⚠️ `con_precios` solo para quien ya ve las compras; los proveedores confidenciales y las
    compras de administración no salen nunca (mismo filtro que `_enriquecer`)."""
    filtro, extra = compras._filtro_visible('operacion')
    activos = {f['producto_id']: f for f in _filas(('pendiente', 'pedido'))}
    con = compras._conn()
    try:
        prods = con.execute('SELECT * FROM productos WHERE archivado=0 ORDER BY nombre').fetchall()
        ult, veces = {}, {}
        for r in con.execute(
                'SELECT i.producto_id, i.cantidad, i.precio_unitario, i.marca, c.fecha, c.moneda, '
                'c.tipo_cambio, pr.nombre AS proveedor FROM compra_items i '
                'JOIN compras c ON c.id=i.compra_id LEFT JOIN proveedores pr ON pr.id=c.proveedor_id '
                'LEFT JOIN categorias cat ON cat.id=c.categoria_id WHERE 1=1' + filtro +
                ' ORDER BY c.fecha, c.id', extra):
            ult[r['producto_id']] = r
            veces[r['producto_id']] = veces.get(r['producto_id'], 0) + 1
        # El stock solo dice algo si alguien lo lleva: casi todo el catálogo está en 0
        # porque nunca se contó, no porque se haya acabado.
        contados = {r['producto_id'] for r in con.execute(
            'SELECT DISTINCT producto_id FROM movimientos_stock')}
    finally:
        con.close()
    hoy = compras.ahora_cl().date()
    out = []
    for p in prods:
        u, a = ult.get(p['id']), activos.get(p['id'])
        ultima = None
        if u:
            ultima = {'fecha': u['fecha'], 'proveedor': u['proveedor'], 'cantidad': u['cantidad'],
                      'marca': u['marca'] or ''}
            if con_precios and u['precio_unitario']:
                ultima['precio'] = _en_clp(u)
        out.append({
            'id': p['id'], 'nombre': p['nombre'], 'unidad': p['unidad'],
            'categoria': (p['categoria_prod'] or '').strip(), 'veces': veces.get(p['id'], 0),
            'stock': p['stock_actual'] if p['stock_actual'] or p['id'] in contados else None,
            'ultima': ultima,
            'activo': a and {
                'estado': a['estado'], 'cantidad': None if a['sin_cantidad'] else a['cantidad_sugerida'],
                'personas': [x['nombre'] for x in a['personas'] if x['nombre']],
                'dias': _dias(a['pedido_en'] if a['estado'] == 'pedido' else a['creado'], hoy)}})
    return out


def _linea(con, linea_id):
    r = con.execute('SELECT * FROM pedidos_personas WHERE id=? AND anulado=0', (linea_id,)).fetchone()
    if not r:
        raise ValueError('Ese pedido ya no está activo')
    return r


def pedir_libre(usuario_id, texto, cantidad=None, urgente=False, nota='', foto=None):
    """Pide algo que no está en el catálogo. Queda a la espera de que quien compra lo asocie
    a un producto (`asociar`) o avise que no se comprará (`descartar`)."""
    texto = compras._norm(texto)[:200]
    if len(texto) < 3:
        raise ValueError('Escribe qué necesitas')
    con = compras._conn()
    try:
        cur = con.execute(
            'INSERT INTO pedidos_personas(usuario_id,cantidad,urgente,nota,texto,foto,creado) '
            'VALUES(?,?,?,?,?,?,?)',
            (usuario_id, compras._cant_pedida(cantidad), 1 if urgente else 0,
             compras._norm(nota)[:300], texto, foto, _ahora()))
        con.commit()
        return cur.lastrowid
    finally:
        con.close()


def libres():
    """Lo pedido que no está en el catálogo y nadie ha revisado. Lo urgente primero."""
    con = compras._conn()
    try:
        filas = compras._rows(con.execute(
            'SELECT l.*, u.nombre AS solicitante FROM pedidos_personas l '
            'LEFT JOIN usuarios u ON u.id=l.usuario_id WHERE l.pendiente_id IS NULL '
            'AND l.anulado=0 AND l.descartado IS NULL ORDER BY l.urgente DESC, l.id'))
    finally:
        con.close()
    hoy = compras.ahora_cl().date()
    for f in filas:
        f['dias'], f['foto'] = _dias(f['creado'], hoy), bool(f['foto'])
    return filas


def _libre(con, linea_id):
    r = _linea(con, linea_id)
    if r['pendiente_id'] or r['descartado']:
        raise ValueError('Ese pedido ya fue revisado')
    return r


def asociar(linea_id, producto_id):
    """Une algo pedido con texto libre a un producto del catálogo, sin perder quién lo pidió."""
    producto_id = int(producto_id or 0)
    if not compras.obtener_producto(producto_id):
        raise ValueError('Elige el producto')
    sugerida = compras.sugerir_cantidad(producto_id)['cantidad'] or 1
    con = compras._conn()
    try:
        con.execute('BEGIN IMMEDIATE')
        l = _libre(con, linea_id)
        activa = con.execute("SELECT * FROM pendientes_compra WHERE producto_id=? AND estado IN "
                             "('pedido','pendiente') ORDER BY estado='pendiente'", (producto_id,)).fetchone()
        if not activa:
            pend = compras._sumar_a_pendiente(con, producto_id, l['cantidad'], sugerida, l['usuario_id'],
                                              'manual', '', _ahora())
        else:
            pend = activa['id']
            if activa['estado'] == 'pendiente':
                compras._mover_cantidad(con, activa, 0, l['cantidad'])
        con.execute('UPDATE pedidos_personas SET pendiente_id=? WHERE id=?', (pend, linea_id))
        con.commit()
    finally:
        con.close()


def descartar(linea_id, motivo):
    """No se comprará. El motivo es obligatorio: lo lee quien lo pidió."""
    motivo = compras._norm(motivo)[:200]
    if not motivo:
        raise ValueError('Escribe el motivo: lo verá quien lo pidió')
    con = compras._conn()
    try:
        con.execute('BEGIN IMMEDIATE')
        _libre(con, linea_id)
        con.execute('UPDATE pedidos_personas SET descartado=? WHERE id=?', (motivo, linea_id))
        con.commit()
    finally:
        con.close()


def anular(linea_id, usuario_id):
    """Una persona retira LO SUYO. Lo que pidieron otros del mismo insumo sigue en pie."""
    con = compras._conn()
    try:
        con.execute('BEGIN IMMEDIATE')
        l = _linea(con, linea_id)
        if l['usuario_id'] != usuario_id:
            raise ValueError('Solo puedes retirar tus propios pedidos')
        if l['descartado']:
            raise ValueError('Ese pedido ya fue revisado')
        con.execute('UPDATE pedidos_personas SET anulado=1 WHERE id=?', (linea_id,))
        if l['pendiente_id']:
            pend = con.execute('SELECT * FROM pendientes_compra WHERE id=?', (l['pendiente_id'],)).fetchone()
            if pend['estado'] != 'pendiente':
                raise ValueError('Ya se pidió al proveedor: avísale a quien compra')
            if con.execute('SELECT 1 FROM pedidos_personas WHERE pendiente_id=? AND anulado=0',
                           (pend['id'],)).fetchone():
                compras._mover_cantidad(con, pend, l['cantidad'] or 0, None)
            else:
                con.execute("UPDATE pendientes_compra SET estado='cancelado', resuelto=? WHERE id=?",
                            (_ahora(), pend['id']))
        con.commit()
    finally:
        con.close()


def mios(usuario_id):
    """Los pedidos de una persona y en qué van. Sin precios ni proveedores."""
    desde = (compras.ahora_cl().date() - timedelta(days=DIAS_MIS_PEDIDOS)).isoformat()
    con = compras._conn()
    try:
        filas = compras._rows(con.execute(
            'SELECT l.id, l.pendiente_id, l.cantidad, l.urgente, l.nota, l.texto, l.descartado, l.creado, '
            'pc.estado, pc.producto_id, pc.pedido_en, pc.resuelto, p.nombre AS producto, p.unidad '
            'FROM pedidos_personas l LEFT JOIN pendientes_compra pc ON pc.id=l.pendiente_id '
            'LEFT JOIN productos p ON p.id=pc.producto_id WHERE l.usuario_id=? AND l.anulado=0 AND ('
            "substr(l.creado,1,10)>=? OR pc.estado IN ('pendiente','pedido') OR "
            '(l.pendiente_id IS NULL AND l.descartado IS NULL)) ORDER BY l.id DESC', (usuario_id, desde)))
    finally:
        con.close()
    for f in filas:
        if not f.pop('pendiente_id'):
            f['estado'] = 'descartado' if f['descartado'] else 'por_revisar'
        elif f['estado'] == 'comprado' and f['pedido_en']:
            f['estado'] = 'llego'
    return filas


def foto_de(linea_id):
    """(archivo, usuario_id) de la foto de un pedido, o None."""
    con = compras._conn()
    try:
        r = con.execute('SELECT foto, usuario_id FROM pedidos_personas WHERE id=?', (linea_id,)).fetchone()
        return (r['foto'], r['usuario_id']) if r and r['foto'] else None
    finally:
        con.close()


# ══════════════════════════════════════════════════════════════════════════════
# PEDIDO LISTO: correo y carrito
# ══════════════════════════════════════════════════════════════════════════════

_PLURAL = {'unidad': 'unidades', 'par': 'pares', 'set': 'sets'}


def _cant_txt(f):
    c, u = f['cantidad_sugerida'], f['unidad'] or 'unidad'
    return f"{compras._fmt_cant(c)} {u if c == 1 else _PLURAL.get(u, u + 's')}"


def texto_pedido(proveedor, items):
    """(asunto, cuerpo) del pedido, en texto plano para correo o WhatsApp."""
    hoy = compras.ahora_cl().date()
    lineas = []
    for f in items:
        extra = [x for x in (f.get('marca') and f"marca {f['marca']}",
                             f.get('codigo') and f"código {f['codigo']}") if x]
        lineas.append(f"- {_cant_txt(f)}: {f['producto_nombre']}"
                      + (f" ({', '.join(extra)})" if extra else ''))
    razon, rut, giro = FACTURACION
    cuerpo = (f"Hola, equipo de {proveedor}:\n\n"
              "Queremos hacer este pedido para la clínica:\n\n" + '\n'.join(lineas) +
              "\n\n¿Nos confirman disponibilidad, el total con despacho y los datos para el pago?\n\n"
              f"Facturar a: {razon}, RUT {rut}, giro {giro}\n"
              f"Despachar a: {notify.CLINICA_DIRECCION}\n"
              f"Teléfono: {notify.CLINICA_TELEFONO}\n\n"
              "Muchas gracias,\nOrtodoncia Richard")
    return f'Pedido Ortodoncia Richard {hoy.strftime("%d-%m-%Y")}', cuerpo


def carrito(items):
    """Lo más cerca del carrito lleno que permite cada tienda, según los enlaces guardados:
      - Shopify (enlace con ?variant=): UN enlace con todos los productos.
      - WooCommerce (enlace con ?add-to-cart=): un enlace por producto, ya con cantidad.
      - Otras (Mercado Libre, AliExpress...): el enlace a la página del producto.
    """
    shopify, enlaces, faltan = {}, [], []
    for f in items:
        if not f.get('url'):
            faltan.append(f['producto_nombre'])
            continue
        p = urlsplit(f['url'])
        q = parse_qs(p.query)
        cant = max(1, math.ceil(f['cantidad_sugerida'] or 1))
        var = (q.get('variant') or [''])[0]
        add = (q.get('add-to-cart') or [''])[0]
        if var.isdigit():
            shopify.setdefault((p.scheme, p.netloc), []).append((f['producto_nombre'], var, cant))
        elif add.isdigit():
            enlaces.append({'producto': f['producto_nombre'], 'cantidad': cant, 'agrega': True,
                            'url': urlunsplit((p.scheme, p.netloc, p.path or '/',
                                               f'add-to-cart={add}&quantity={cant}', ''))})
        else:
            enlaces.append({'producto': f['producto_nombre'], 'cantidad': cant, 'agrega': False,
                            'url': f['url']})
    completos = [{'url': f"{esq}://{host}/cart/" + ','.join(f'{v}:{c}' for _, v, c in its),
                  'productos': [n for n, _, _ in its]} for (esq, host), its in shopify.items()]
    return {'completos': completos, 'enlaces': enlaces, 'sin_enlace': faltan}


def tablero():
    """Todo lo que muestra la pestaña Solicitudes: por comprar (agrupado por proveedor,
    con su pedido armado), en camino y comprado hace poco."""
    pend = _enriquecer(_filas(('pendiente',)))
    pend.sort(key=lambda f: not f['urgente'])        # lo urgente primero (orden estable)
    sin_catalogo = libres()
    con = compras._conn()
    try:
        provs = {r['id']: dict(r) for r in con.execute('SELECT * FROM proveedores')}
    finally:
        con.close()
    grupos = {}
    for f in pend:
        grupos.setdefault(f['proveedor_id'], []).append(f)
    out = []
    for pid, items in grupos.items():
        pr = provs.get(pid) or {}
        asunto, cuerpo = texto_pedido(pr['nombre'], items) if pid else ('', '')
        out.append({
            'proveedor_id': pid, 'proveedor': pr.get('nombre'),
            'email': pr.get('email_pedido') or '', 'whatsapp': pr.get('whatsapp_pedido') or '',
            'web': pr.get('web_pedido') or '', 'items': items,
            'total_ref': sum((f['precio_ref'] or 0) * f['cantidad_sugerida'] for f in items),
            'sin_precio': sum(1 for f in items if not f['precio_ref']),
            'asunto': asunto, 'cuerpo': cuerpo, 'carrito': carrito(items) if pid else None})
    out.sort(key=lambda g: (not any(f['urgente'] for f in g['items']), g['proveedor_id'] is None,
                            -len(g['items']), g['proveedor'] or ''))
    desde = (compras.ahora_cl().date() - timedelta(days=DIAS_COMPRADOS)).isoformat()
    return {'grupos': out, 'n_pendientes': len(pend) + len(sin_catalogo), 'libres': sin_catalogo,
            'pedidos': _enriquecer(_filas(('pedido',))),
            'comprados': _enriquecer(_filas(('comprado',), desde))[::-1]}


def limpiar_contacto(campos):
    """Valida los datos de pedido de un proveedor antes de guardarlos (lanza ValueError)."""
    out = {}
    if 'email_pedido' in campos:
        e = (campos['email_pedido'] or '').strip()
        if e and not re.fullmatch(r'[^@\s,;<>?&]+@[^@\s,;<>?&]+\.[^@\s,;<>?&]+', e):
            raise ValueError('El correo para pedidos no es válido')
        out['email_pedido'] = e
    if 'whatsapp_pedido' in campos:
        d = re.sub(r'\D', '', campos['whatsapp_pedido'] or '')
        if len(d) == 9 and d[0] == '9':
            d = '56' + d
        if d and not 10 <= len(d) <= 15:
            raise ValueError('El WhatsApp para pedidos no es válido (ej: +56 9 1234 5678)')
        out['whatsapp_pedido'] = d
    if 'web_pedido' in campos:
        out['web_pedido'] = _url_ok(campos['web_pedido'])
    return out


# ══════════════════════════════════════════════════════════════════════════════
# SECCIÓN DEL CORREO DIARIO
# ══════════════════════════════════════════════════════════════════════════════

def _hace(n):
    return 'hoy' if n <= 0 else 'ayer' if n == 1 else f'hace {n} días'


def resumen():
    """Lo pendiente y lo pedido, con el HTML ya hecho para pegar en el correo diario."""
    pend, ped = _enriquecer(_filas(('pendiente',))), _enriquecer(_filas(('pedido',)))
    # Lo que no está en el catálogo también es algo por comprar.
    pend += [{'producto_nombre': l['texto'], 'cantidad_sugerida': l['cantidad'] or 0, 'unidad': 'unidad',
              'sin_cantidad': l['cantidad'] is None, 'proveedor': None, 'estado': 'pendiente',
              'dias': l['dias'], 'urgente': bool(l['urgente'])} for l in libres()]
    pend.sort(key=lambda f: not f['urgente'])
    return {'pendientes': len(pend), 'pedidos': len(ped), 'html': resumen_html(pend, ped),
            'items': [{'producto': f['producto_nombre'], 'cantidad': _cant_txt(f),
                       'proveedor': f['proveedor'], 'estado': f['estado'], 'dias': f['dias'],
                       'urgente': f['urgente']}
                      for f in pend + ped]}


URGENTE_HTML = ' <b style="color:#c53030;font-size:12px;">URGENTE</b>'


def resumen_html(pend, ped):
    """Estilos en línea y tablas: es lo que Gmail y Outlook muestran igual (regla 6)."""
    td = 'padding:7px 10px;border-bottom:1px solid #e2e8f0;font-size:14px;text-align:left;'
    th = td + 'color:#4a5568;font-size:12px;'

    def tabla(filas, col, tardio):
        cuerpo = ''.join(
            f'<tr><td style="{td}">{escape(f["producto_nombre"])}'
            f'{URGENTE_HTML if f.get("urgente") else ""}</td>'
            f'<td style="{td}">{"Queda poco" if f.get("sin_cantidad") else escape(_cant_txt(f))}</td>'
            f'<td style="{td}">{escape(f["proveedor"] or "Por definir")}</td>'
            f'<td style="{td}{"color:#c05621;font-weight:700;" if tardio(f) else "color:#4a5568;"}">'
            f'{_hace(f["dias"])}</td></tr>' for f in filas[:MAX_FILAS_CORREO])
        resto = len(filas) - MAX_FILAS_CORREO
        return (f'<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;">'
                f'<tr><th style="{th}">Producto</th><th style="{th}">Cantidad</th>'
                f'<th style="{th}">Proveedor</th><th style="{th}">{col}</th></tr>{cuerpo}</table>'
                + (f'<p style="font-size:13px;color:#4a5568;margin:6px 0;">y {resto} más en el sitio.</p>'
                   if resto > 0 else ''))

    h = ('<h3 style="color:#1A2E4A;border-bottom:2px solid #C9A84C;padding-bottom:4px;'
         f'margin-top:24px;">🛒 Compras pendientes ({len(pend)})</h3>')
    if pend:
        h += tabla(pend, 'Solicitado', lambda f: f['dias'] >= 7)
    else:
        h += '<p style="font-size:14px;margin:8px 0;">No hay nada pendiente por comprar.</p>'
    if ped:
        h += (f'<p style="font-size:14px;font-weight:700;color:#1A2E4A;margin:16px 0 4px;">'
              f'Pedido, falta que llegue ({len(ped)})</p>' + tabla(ped, 'Pedido', lambda f: f['atrasado']))
    if pend or ped:
        h += (f'<p style="margin:14px 0;"><a href="{URL_SITIO}#solicitudes" style="display:inline-block;'
              'background:#1A2E4A;color:#ffffff;padding:8px 16px;border-radius:6px;text-decoration:none;'
              'font-size:14px;font-weight:700;">Revisar y pedir</a></p>')
    return h
