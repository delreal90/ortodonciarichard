/* Compras y Stock — Ortodoncia Richard
   SPA vanilla. Servida por el backend Flask en /compras, así que la API es del
   mismo origen (sin CORS). Se puede forzar otro backend con localStorage.compras_api. */
'use strict';

const API = (localStorage.getItem('compras_api') || '').replace(/\/$/, '');
// Entrada con el QR de un área: el token va en la dirección y no se guarda, así no pisa la
// sesión de quien ya usaba Compras en ese celular. Recargar la página vuelve a entrar.
const QR = (/^#qr=([\w-]+)$/.exec(location.hash) || [])[1];
addEventListener('hashchange', () => { if (location.hash.startsWith('#qr=')) location.reload(); });
let TOKEN = QR || localStorage.getItem('compras_token') || '';
let ME = null;
const CACHE = { categorias: [], proveedores: [], productos: [] };

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const clp = n => '$' + Math.round(Number(n) || 0).toLocaleString('es-CL');
// 'YYYY-MM-DD' → 'DD-MM-AA' (cómo se leen las fechas en la clínica). Lo que no calce
// con el formato se muestra tal cual, para no esconder un dato raro.
const fechaCorta = f => { const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(f || ''); return m ? `${m[3]}-${m[2]}-${m[1].slice(2)}` : (f || ''); };
const money = (n, moneda) => moneda === 'USD'
  ? 'US$' + (Number(n) || 0).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
  : clp(n);
// Escapa tambien la comilla SIMPLE: hoy todos los usos van dentro de atributos
// con comillas dobles, pero el dia que alguien escriba algo dentro de comillas
// simples (o un proveedor se llame "O'Higgins"), sin esto se rompe el HTML.
const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => (
  { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
// Permisos por CAPACIDAD (ME.caps viene del backend según el rol).
const puede = cap => (ME?.caps || []).includes(cap);
const ROLES_LABEL = {
  admin: 'Administrador (todo)',
  registro: 'Registro (ingresa compras y stock)',
  inventario: 'Inventario (stock e insumos; sin sueldos ni reportes)',
  solicitante: 'Solicitante (ve, escanea, pide compras)',
  pedidos: 'Pide insumos (solo pide y ve lo suyo, sin precios)',
  lectura: 'Lectura (solo ver)',
  escaner: 'Escáner (solo escanear salidas)',
  equipo: 'Sin acceso a Compras',
};
const PUESTOS_LABEL = { '': '— sin puesto —', secretaria: 'Recepción', asistente_orto: 'Asistente de ortodoncia',
  asistente_vial: 'Asistente Dr. Vial', aseo: 'Aseo' };
const ROLES_TAREAS_LABEL = { '': 'Sin acceso', personal: 'Personal', admin: 'Administrador' };
const optsRolTareas = sel => Object.entries(ROLES_TAREAS_LABEL).map(([v, l]) =>
  `<option value="${v}" ${(sel || '') === v ? 'selected' : ''}>${l}</option>`).join('');
const optsPuesto = sel => Object.entries(PUESTOS_LABEL).map(([v, l]) =>
  `<option value="${v}" ${(sel || '') === v ? 'selected' : ''}>${l}</option>`).join('');
const AMBITO_LABEL = {
  operacion: '🧰 Operación (insumos, materiales, reparaciones)',
  administracion: '🏦 Administración (sueldos, honorarios, impuestos, seguros)',
  sin_categoria: '(sin categoría)',
};
// Formas de pago. Las tarjetas de crédito van por separado para poder cuadrar cada
// una contra su cartola. 'credito' (sin tarjeta) solo existe en compras antiguas: se
// muestra, pero ya no se ofrece al registrar.
const FORMAS_PAGO = [
  ['transferencia', 'Transferencia'], ['efectivo', 'Efectivo'], ['debito', 'Débito'],
  ['tc_oficina_ods', 'T. Crédito Oficina ODS'], ['tc_oficina_row', 'T. Crédito Oficina ROW'],
  ['tc_oficina_adv', 'T. Crédito Oficina ADV'], ['tc_personal_ods', 'T. Crédito Personal ODS'],
  ['tc_personal_row', 'T. Crédito Personal ROW'], ['tc_personal_adv', 'T. Crédito Personal ADV'],
  ['tc_otro', 'T. Crédito Otro'], ['cheque', 'Cheque'], ['otro', 'Otro'],
];
const PAGO_LEGADO = { credito: 'T. Crédito (sin especificar)' };
const labelPago = v => (FORMAS_PAGO.find(f => f[0] === v) || [])[1] || PAGO_LEGADO[v] || v || '';
// <option>s del selector. Si la compra ya tiene un valor antiguo, se muestra para no
// cambiárselo sin querer al editar.
const optsPago = (sel) => (sel && PAGO_LEGADO[sel] ? `<option value="${sel}" selected>${PAGO_LEGADO[sel]}</option>` : '') +
  FORMAS_PAGO.map(([v, l]) => `<option value="${v}" ${sel === v ? 'selected' : ''}>${l}</option>`).join('');
const ROLES_ORDEN = ['registro', 'inventario', 'solicitante', 'pedidos', 'escaner', 'equipo', 'lectura', 'admin'];
const optsRoles = sel => ROLES_ORDEN.map(r =>
  `<option value="${r}" ${sel === r ? 'selected' : ''}>${ROLES_LABEL[r]}</option>`).join('');
// <optgroup> por ámbito: al elegir categoría se ve de inmediato si el gasto es
// operativo (insumos) o administrativo (sueldos, impuestos).
const optsCategorias = (sel) => ['operacion', 'administracion'].map(amb => {
  const cats = (CACHE.categorias || []).filter(c => (c.ambito || 'operacion') === amb);
  if (!cats.length) return '';
  return `<optgroup label="${AMBITO_LABEL[amb]}">` + cats.map(c =>
    `<option value="${c.id}" ${String(sel) === String(c.id) ? 'selected' : ''}>${esc(c.nombre)}</option>`).join('') + '</optgroup>';
}).join('');

// ── API ────────────────────────────────────────────────────────────────────
async function api(path, opts = {}) {
  const o = { headers: {}, ...opts };
  o.headers['X-Compras-Token'] = TOKEN;
  if (o.body && !(o.body instanceof FormData)) {
    o.headers['Content-Type'] = 'application/json';
    o.body = JSON.stringify(o.body);
  }
  const r = await fetch(API + path, o);
  if (r.status === 401 && ME) { logout(); throw new Error('Sesión expirada'); }
  const ct = r.headers.get('content-type') || '';
  if (!ct.includes('application/json')) {
    if (!r.ok) throw new Error('Error ' + r.status);
    return r;
  }
  const j = await r.json();
  if (!r.ok || j.ok === false) throw new Error(j.error || 'Error ' + r.status);
  return j;
}

// ── UI helpers ───────────────────────────────────────────────────────────────
function toast(msg, tipo = '') {
  const t = document.createElement('div');
  t.className = 'toast ' + tipo;
  t.textContent = msg;
  $('#toast').appendChild(t);
  setTimeout(() => t.remove(), tipo === 'err' ? 4500 : 2600);
}
function modal(html) {
  const root = $('#modalRoot');
  root.innerHTML = `<div class="overlay"><div class="modal">${html}</div></div>`;
  root.querySelector('.overlay').addEventListener('click', e => {
    if (e.target.classList.contains('overlay')) closeModal();
  });
  return root.querySelector('.modal');
}
function closeModal() { $('#modalRoot').innerHTML = ''; }

// ── Auth ─────────────────────────────────────────────────────────────────────
async function boot() {
  try {
    const j = await api('/api/compras/me');
    ME = j.usuario;
    entrarApp();
  } catch (e) {
    if (QR) return pantallaQR(e.message === 'Error 401');
    let configurado = true;
    try { const r = await fetch(API + '/api/compras/me'); const jj = await r.json(); configurado = jj.configurado !== false; }
    catch { configurado = true; }
    mostrarAuth(configurado);
  }
}

// El QR no abrió: o lo cambiaron, o el celular está sin internet.
function pantallaQR(anulado) {
  $('#auth').classList.add('hidden'); $('#app').classList.add('hidden');
  $('#modalRoot').innerHTML = `<div class="overlay"><div class="modal"><h3>${anulado ? 'Este QR ya no sirve' : 'No se pudo conectar'}</h3>
    <p style="margin-bottom:16px">${anulado ? 'Lo cambiaron por uno nuevo. Escanea el que está pegado ahora o pídelo a quien administra Compras.' : 'Revisa el internet del celular y vuelve a intentar.'}</p>
    ${anulado ? '' : '<button class="btn gold" style="width:100%" onclick="location.reload()">Reintentar</button>'}</div></div>`;
}

function mostrarAuth(configurado) {
  $('#app').classList.add('hidden');
  $('#auth').classList.remove('hidden');
  const setup = !configurado;
  $('#authTitle').textContent = setup ? 'Configuración inicial' : 'Compras y Stock';
  $('#authSub').textContent = setup ? 'Crea la primera cuenta de administrador.' : 'Ingresa con tu cuenta.';
  $('#setupNombre').classList.toggle('hidden', !setup);
  $('#btnAuth').textContent = setup ? 'Crear administrador' : 'Entrar';
  $('#authHint').textContent = setup ? 'Esta cuenta podrá crear más usuarios después.' : '';
  $('#btnAuth').onclick = () => setup ? doSetup() : doLogin();
  $('#inPass').onkeydown = e => { if (e.key === 'Enter') $('#btnAuth').click(); };
}

async function doLogin() {
  try {
    const j = await api('/api/compras/login', { method: 'POST', body: { email: $('#inEmail').value, password: $('#inPass').value } });
    TOKEN = j.token; localStorage.setItem('compras_token', TOKEN); ME = j.usuario; entrarApp();
  } catch (e) { toast(e.message, 'err'); }
}
async function doSetup() {
  try {
    const j = await api('/api/compras/setup', { method: 'POST', body: { nombre: $('#inNombre').value, email: $('#inEmail').value, password: $('#inPass').value } });
    TOKEN = j.token; localStorage.setItem('compras_token', TOKEN); ME = j.usuario; entrarApp();
  } catch (e) { toast(e.message, 'err'); }
}
function logout() {
  if (QR) return pantallaQR(true);
  api('/api/compras/logout', { method: 'POST' }).catch(() => {});
  TOKEN = ''; ME = null; localStorage.removeItem('compras_token');
  $('#app').classList.add('hidden'); mostrarAuth(true);
}

// Qué capacidad exige cada pestaña.
const TAB_CAP = { compras: 'registrar', historial: 'historial', stock: 'stock',
  escanear: 'escanear', pedir: 'pedir', solicitudes: 'solicitar', detallar: 'registrar', recurrentes: 'recurrentes',
  gastosfijos: 'admin', etiquetas: 'registrar', reportes: 'reportes', admin: 'admin' };

async function entrarApp() {
  $('#auth').classList.add('hidden');
  $('#app').classList.remove('hidden');
  $('#uName').textContent = ME.nombre;
  $('#uRole').textContent = ME.rol === 'pedidos' ? ME.nombre : ME.rol;
  if (ME.rol === 'pedidos') $('#uName').textContent = '';
  $('#btnLogout').onclick = logout;
  $('#btnLogout').classList.toggle('hidden', !!QR);
  // mostrar solo las pestañas permitidas por el rol
  $$('#tabs button').forEach(b => b.classList.toggle('hidden', !puede(TAB_CAP[b.dataset.tab])));
  // Las tareas viven en su propio sitio (/tareas, mismo usuario y clave). Quien solo
  // usa tareas no tiene nada que hacer acá: se va directo allá.
  if (ME.rol === 'equipo') { location.href = '/tareas'; return; }
  $('#lnkTareas').classList.toggle('hidden', !puede('tareas'));
  actualizarBadge(ME.pendientes || 0);
  actualizarBadgeDet(ME.por_detallar || 0);
  actualizarBadgeFijos(ME.gastos_fijos_atrasados || 0);
  refrescarBadgeEtq();
  if (ME.rol !== 'pedidos') await recargarCaches();   // ese rol no lee ninguna: abre al tiro
  // Quien lleva el inventario y tiene facturas esperando sus productos entra directo
  // ahí: es su tarea pendiente. Si no, la primera pestaña visible (un escáner-solo
  // abre directo en Escanear).
  if (ME.por_detallar > 0 && puede('solo_operacion')) return irTab('detallar');
  // El botón del correo diario trae directo a lo pendiente.
  const visibles = $$('#tabs button').filter(b => !b.classList.contains('hidden'));
  $('#tabs').classList.toggle('hidden', visibles.length < 2);   // con una sola pestaña, la barra sobra
  if (location.hash === '#solicitudes' && puede('solicitar')) return irTab('solicitudes');
  // El enlace que se deja en el chat de insumos.
  if (location.hash === '#pedir' && puede('pedir')) return irTab('pedir');
  const primera = visibles[0];
  irTab(primera ? primera.dataset.tab : 'escanear');
}

function actualizarBadge(n) {
  const b = $('#badgePend'); if (!b) return;
  b.textContent = n;
  b.classList.toggle('hidden', !(n > 0 && puede('solicitar')));
}
function actualizarBadgeDet(n) {
  const b = $('#badgeDet'); if (!b) return;
  b.textContent = n;
  b.classList.toggle('hidden', !(n > 0 && puede('registrar')));
}
function actualizarBadgeFijos(n) {
  const b = $('#badgeFijos'); if (!b) return;
  b.textContent = n;
  b.classList.toggle('hidden', !(n > 0 && puede('admin')));
}
async function refrescarBadgeDet() {
  if (!puede('registrar')) return;
  try { actualizarBadgeDet((await api('/api/compras/por-detallar')).compras.length); } catch {}
}
async function refrescarPendientesBadge() {
  if (!puede('solicitar')) return;
  try { actualizarBadge((await api('/api/compras/me')).usuario.pendientes); } catch {}
}

async function recargarCaches() {
  // Cada caché se carga solo si el rol tiene permiso; si falla, queda vacío (ej. un
  // usuario "escáner" no accede a categorías/proveedores y no debe romper).
  const safe = async (path, field) => { try { return (await api(path))[field]; } catch { return []; } };
  const [c, p, pr] = await Promise.all([
    safe('/api/compras/categorias', 'categorias'),
    safe('/api/compras/proveedores', 'proveedores'),
    safe('/api/compras/productos?detalle=1', 'productos')]);
  CACHE.categorias = c; CACHE.proveedores = p; CACHE.productos = pr;
}

// ── Tabs ─────────────────────────────────────────────────────────────────────
const RENDER = {};
function irTab(tab) {
  $$('#tabs button').forEach(b => b.classList.toggle('active', b.dataset.tab === tab));
  $$('main > section').forEach(s => s.classList.toggle('hidden', s.id !== 'tab-' + tab));
  (RENDER[tab] || (() => {}))();
}
$('#tabs').addEventListener('click', e => { const b = e.target.closest('button'); if (b) irTab(b.dataset.tab); });

/* ══════════════════ BUSCADOR reutilizable ══════════════════ */
// Crea un buscador con dropdown. onPick(item), onCrear(texto)->item|null (opcional).
function buscador({ items, placeholder, onPick, onCrear, labelKey = 'nombre', valorInicial = '' }) {
  const wrap = document.createElement('div');
  wrap.className = 'search';
  wrap.innerHTML = `<input placeholder="${esc(placeholder)}" value="${esc(valorInicial)}"><div class="results hidden"></div>`;
  const inp = wrap.querySelector('input'), res = wrap.querySelector('.results');
  const cerrar = () => res.classList.add('hidden');
  const pintar = () => {
    const q = inp.value.trim().toLowerCase();
    const match = items.filter(i => (i[labelKey] || '').toLowerCase().includes(q)).slice(0, 8);
    let html = match.map(i => `<div data-id="${i.id}">${esc(i[labelKey])}${i.rut ? ' · ' + esc(i.rut) : ''}${i.stock_actual != null ? ` · stock ${i.stock_actual}` : ''}</div>`).join('');
    if (onCrear && q) html += `<div class="add" data-crear="1">➕ Crear "${esc(inp.value.trim())}"</div>`;
    res.innerHTML = html || '<div class="muted" style="padding:9px 12px">Sin resultados</div>';
    res.classList.remove('hidden');
  };
  inp.addEventListener('focus', pintar);
  inp.addEventListener('input', pintar);
  inp.addEventListener('blur', () => setTimeout(cerrar, 180));
  res.addEventListener('click', async e => {
    const d = e.target.closest('div'); if (!d) return;
    if (d.dataset.crear) {
      const item = await onCrear(inp.value.trim());
      if (item) { inp.value = item[labelKey]; onPick(item); cerrar(); }
      return;
    }
    if (d.dataset.id) {
      const item = items.find(i => String(i.id) === d.dataset.id);
      inp.value = item[labelKey]; onPick(item); cerrar();
    }
  });
  return { wrap, input: inp, reset: () => { inp.value = ''; } };
}

/* ══════════════════ TAB: NUEVA COMPRA ══════════════════ */
let compraItems = [];   // {producto_id, producto_nombre, unidad, cantidad, precio_unitario}
let compraProvId = null, compraFoto = null;
let tcEditadoAMano = false;   // si la persona escribió el tipo de cambio, no se pisa
let cuotaInicioAMano = false; // idem con el mes de la primera cuota
// Editar una compra del Historial abre ESTE mismo formulario, lleno. EDIT_COMPRA es el
// pedido (lo pone editarCompra); compraEditando, la compra que el formulario está
// editando. Salir de la pestaña y volver deja una compra nueva en blanco.
let EDIT_COMPRA = null, compraEditando = null;
let PRECARGA = null;   // lo que llegó de un pedido (pestaña Solicitudes) para no reescribirlo

function editarCompra(c) {
  closeModal();
  EDIT_COMPRA = c;
  irTab('compras');
}

RENDER.compras = () => {
  if (!puede('registrar')) { $('#tab-compras').innerHTML = soloLectura(); return; }
  compraEditando = EDIT_COMPRA; EDIT_COMPRA = null;
  const ed = compraEditando;
  compraItems = []; compraProvId = null; compraFoto = null; tcEditadoAMano = false; cuotaInicioAMano = false;
  const s = $('#tab-compras');
  const hoy = new Date().toISOString().slice(0, 10);
  s.innerHTML = `
    <div class="card">
      <div class="flex"><h2 style="margin:0">${ed ? `✏️ Editar compra #${ed.id}` : 'Nueva compra'}</h2><div class="spacer"></div>
        ${ed ? '<button class="btn ghost sm" id="cCancelarEd">← Volver al historial sin guardar</button>' : ''}</div>
      <div class="sub">${ed ? 'Cambia lo que necesites y aprieta «Guardar cambios». Si cambias productos o cantidades, el stock se ajusta solo por la diferencia.'
        : 'Ingresa una factura o boleta con uno o varios productos.'}</div>
      <div class="row c2">
        <div class="field"><label>Fecha de compra</label><input type="date" id="cFecha" value="${hoy}"></div>
        <div class="field"><label>Proveedor</label><div id="cProvSlot"></div></div>
      </div>
      <div class="row c3">
        <div class="field"><label>Tipo de documento</label>
          <select id="cTipoDoc"><option value="factura">Factura</option><option value="boleta">Boleta</option><option value="otro">Otro</option></select></div>
        <div class="field"><label>N° documento</label><input id="cNroDoc" placeholder="Ej: 12345"></div>
        <div class="field"><label>Forma de pago</label>
          <select id="cPago">${optsPago('transferencia')}</select></div>
      </div>
      <div class="row c3" id="cuotasRow">
        <div class="field"><label>Cuotas o cheques</label>
          <input id="cCuotas" type="number" min="1" max="48" step="1" value="1"
                 title="Si pagaste en 3 cuotas o con 3 cheques, pon 3: el gasto se reparte en 3 meses"></div>
        <div class="field hidden" id="cCuotaIniWrap"><label>Primera cuota en</label>
          <input id="cCuotaIni" type="month"></div>
        <div class="field" style="align-self:end"><p class="muted" id="cCuotasNota" style="font-size:12px;margin:0 0 10px">
          1 = pago único: todo el gasto cuenta en el mes de la compra.</p></div>
      </div>
      <div class="field hidden" id="cPeriodoWrap"><label>Mes que cubre (gasto fijo)</label>
        <input id="cPeriodo" type="month" style="max-width:220px">
        <p class="muted" style="font-size:12px;margin-top:4px">El mes al que corresponde este pago en «🗓️ Gastos fijos»
          (puede ser distinto del mes en que se pagó: el arriendo de julio pagado el 3 de agosto cubre julio).</p></div>
      <div class="row c3">
        <div class="field"><label>Tipo de gasto</label>
          <select id="cTipoGasto"><option value="variable">Variable</option><option value="fijo">Fijo</option>${puede('recurrentes') ? '<option value="recurrente">Recurrente (mensual)</option>' : ''}</select></div>
        <div class="field"><label>Categoría</label><select id="cCategoria"></select></div>
        <div class="field"><label>Foto factura/boleta (opcional)</label>
          <input type="file" id="cFoto" accept="image/*,application/pdf" capture="environment">
          ${ed && ed.foto_path ? `<p class="muted" style="font-size:12px;margin-top:4px">📎 <a href="${API}/api/compras/foto/${encodeURIComponent(ed.foto_path)}" target="_blank">Ya tiene un documento adjunto</a> — subir otro lo reemplaza.</p>` : ''}</div>
      </div>
      <div class="row c4">
        <div class="field"><label>Moneda</label>
          <select id="cMoneda"><option value="CLP">Peso chileno (CLP)</option><option value="USD">Dólar (USD)</option></select></div>
        <div class="field hidden" id="cTCWrap"><label>Tipo de cambio (CLP por USD)</label>
          <input id="cTipoCambio" type="number" step="any" min="0" placeholder="Ej: 950">
          <p class="muted" id="cTCNota" style="font-size:12px;margin-top:4px"></p></div>
        <div class="field"><label>Costo despacho <span id="cDespLabel">(CLP)</span></label>
          <input id="cDespacho" type="number" step="any" min="0" value="0"></div>
        <div class="field"><label>Costo importación (CLP, opcional)</label>
          <input id="cImportacion" type="number" step="any" min="0" value="0"
                 title="Aduana/courier (FedEx, DHL). Suele llegar después — también se puede agregar editando la compra."></div>
      </div>
    </div>

    <div class="card">
      <h2>Productos</h2>
      <div class="sub">Busca el producto; si no existe, créalo al vuelo. Para un gasto sin productos (arriendo, luz, servicios) deja esto vacío e ingresa el monto directo abajo.</div>
      <div id="addProdSlot" class="field"></div>
      <div class="item-row item-head"><div>Producto</div><div>Marca</div><div>Cant.</div><div>Precio unit.</div><div class="right">Subtotal</div><div></div></div>
      <div id="itemsBox"></div>
      <div id="itemsEmpty" class="empty">Aún no agregas productos.</div>
      <div id="montoDirectoWrap" class="field" style="margin-top:12px;max-width:260px">
        <label id="cMontoLabel">Monto total (gasto sin productos)</label>
        <input id="cMontoDirecto" type="number" step="any" min="0" placeholder="Ej: 850000">
      </div>
      <div id="detWrap" style="margin-top:10px;padding:12px;background:var(--light-bg);border-radius:10px">
        <div class="flex" style="gap:8px;align-items:flex-start;cursor:pointer" id="cDetPendRow">
          <input type="checkbox" id="cDetPend" style="width:auto;margin-top:3px">
          <span><b>📥 Los productos de esta factura los ingresa otra persona</b><br>
            <span class="muted" style="font-size:12px">Guarda la factura con su total y forma de pago. Quien lleva el
            inventario la verá en «📥 Por detallar» e ingresará los productos (stock y precios).</span></span></div>
        <textarea id="cDetNota" class="hidden" rows="2" style="margin-top:8px"
          placeholder="Nota para quien ingresa los productos (opcional). Ej: la factura está en el escritorio"></textarea>
      </div>
      <div id="recurBox" class="field hidden" style="margin-top:14px;padding:14px;background:var(--light-bg);border-radius:10px">
        <label style="margin-bottom:10px">🔁 Este gasto se repite cada mes</label>
        <div class="row c2">
          <div class="field"><label>Nombre del cargo</label><input id="rNombre" placeholder="Ej: Google Workspace"></div>
          <div class="field"><label>Día del mes en que se cobra</label>
            <input id="rDiaMes" type="number" min="1" max="31" value="1"
                   title="Si el mes no tiene ese día (ej. 31 en febrero), se cobra el último día del mes"></div>
        </div>
        <div class="row c2">
          <div class="field"><label>Hasta cuándo</label>
            <select id="rHasta"><option value="indef">Indefinido</option><option value="fecha">Hasta una fecha</option></select></div>
          <div class="field hidden" id="rFechaFinWrap"><label>Fecha de término</label><input id="rFechaFin" type="date"></div>
        </div>
        <p class="muted" style="font-size:12px">Se genera solo, cada mes, hasta que lo cortes desde la pestaña 🔁 Recurrentes.</p>
      </div>
      <div class="flex" style="margin-top:8px;border-top:2px solid var(--line);padding-top:12px">
        <div class="spacer"></div>
        <div style="font-size:13px;color:var(--text-mid)">TOTAL</div>
        <div id="cTotal" style="font-size:22px;font-weight:700;color:var(--navy);min-width:120px;text-align:right">$0</div>
      </div>
    </div>

    <div class="field" id="notaSlot"><label>Notas (opcional)</label><textarea id="cNotas" rows="2"></textarea></div>
    <div class="flex"><div class="spacer"></div>
      ${ed ? '<button class="btn ghost" id="cCancelarEd2">Cancelar</button>' : ''}
      <button class="btn gold" id="cGuardar">💾 ${ed ? 'Guardar cambios' : 'Guardar compra'}</button></div>
  `;

  // proveedor
  const provBus = buscador({
    items: CACHE.proveedores, placeholder: 'Buscar proveedor…', valorInicial: ed ? (ed.proveedor_nombre || '') : '',
    onPick: it => { compraProvId = it.id; },
    onCrear: async txt => {
      try { const j = await api('/api/compras/proveedores', { method: 'POST', body: { nombre: txt } });
        const nuevo = { id: j.id, nombre: txt }; CACHE.proveedores.push(nuevo); return nuevo;
      } catch (e) { toast(e.message, 'err'); return null; }
    }
  });
  $('#cProvSlot').appendChild(provBus.wrap);

  // categorías, agrupadas por ámbito (operación vs administración)
  $('#cCategoria').innerHTML = '<option value="">(sin categoría)</option>' + optsCategorias();

  // agregar producto
  const prodBus = buscador({
    items: CACHE.productos, placeholder: 'Buscar o crear producto…',
    onPick: it => { agregarItem(it); prodBus.reset(); },
    onCrear: async txt => { const p = await modalNuevoProducto(txt); if (p) { agregarItem(p); prodBus.reset(); } return null; }
  });
  $('#addProdSlot').appendChild(prodBus.wrap);

  $('#cFoto').onchange = subirFoto;
  $('#cGuardar').onclick = guardarCompra;
  $('#cMontoDirecto').oninput = recalcTotal;
  const onDetPend = () => {
    const on = $('#cDetPend').checked;
    $('#cDetNota').classList.toggle('hidden', !on);
    $('#cMontoLabel').textContent = on ? 'Total de la factura' : 'Monto total (gasto sin productos)';
  };
  $('#cDetPend').onchange = onDetPend;
  $('#cDetPendRow').onclick = e => { if (e.target.id !== 'cDetPend') { $('#cDetPend').checked = !$('#cDetPend').checked; onDetPend(); } };
  const onMoneda = () => {
    const usd = $('#cMoneda').value === 'USD';
    $('#cTCWrap').classList.toggle('hidden', !usd);
    $('#cDespLabel').textContent = usd ? '(USD)' : '(CLP)';
    if (usd) autocompletarDolar();
    recalcTotal();
  };
  $('#cMoneda').onchange = onMoneda;
  $('#cTipoCambio').oninput = () => { tcEditadoAMano = true; $('#cTCNota').textContent = ''; recalcTotal(); };
  $('#cFecha').onchange = () => { if ($('#cMoneda').value === 'USD') autocompletarDolar(); };
  $('#cDespacho').oninput = recalcTotal;
  $('#cImportacion').oninput = recalcTotal;
  $('#cTipoGasto').onchange = () => pintarItems();
  $('#rHasta').onchange = e => $('#rFechaFinWrap').classList.toggle('hidden', e.target.value !== 'fecha');
  $('#cCuotas').oninput = pintarCuotas;
  $('#cCuotaIni').oninput = () => { cuotaInicioAMano = true; pintarCuotas(); };
  const fechaPrev = $('#cFecha').onchange;
  $('#cFecha').onchange = e => { fechaPrev(e); pintarCuotas(); };
  if (ed) llenarEdicion(ed, onMoneda);
  else if (PRECARGA) {
    const prov = CACHE.proveedores.find(p => p.id === PRECARGA.proveedor_id);
    if (prov) { compraProvId = prov.id; provBus.input.value = prov.nombre; }
    compraItems = PRECARGA.items.map(p => ({ producto_id: p.producto_id, producto_nombre: p.producto_nombre,
      unidad: p.unidad || 'unidad', marca: p.marca || '', cantidad: Number(p.cantidad_sugerida) || 1,
      precio_unitario: p.precio_ref || 0, paq: false }));
  }
  PRECARGA = null;
  pintarItems();
};

// Pone la compra que se edita en el formulario de Nueva compra.
function llenarEdicion(c, onMoneda) {
  const v = (id, val) => { const el = $(id); if (el && val != null) el.value = val; };
  compraProvId = c.proveedor_id || null;
  compraFoto = c.foto_path || null;
  v('#cFecha', c.fecha); v('#cTipoDoc', c.tipo_doc || 'factura'); v('#cNroDoc', c.nro_doc || '');
  $('#cPago').innerHTML = optsPago(c.forma_pago);
  if (c.tipo_gasto === 'recurrente' && !$('#cTipoGasto option[value=recurrente]'))
    $('#cTipoGasto').insertAdjacentHTML('beforeend', '<option value="recurrente">Recurrente (mensual)</option>');
  v('#cTipoGasto', c.tipo_gasto || 'variable');
  $('#cCategoria').innerHTML = '<option value="">(sin categoría)</option>' + optsCategorias(c.categoria_id);
  v('#cMoneda', c.moneda || 'CLP');
  tcEditadoAMano = true;                        // el tipo de cambio guardado no se pisa
  v('#cTipoCambio', c.tipo_cambio || '');
  onMoneda();
  v('#cDespacho', c.costo_despacho || 0); v('#cImportacion', c.costo_importacion || 0);
  v('#cNotas', c.notas || '');
  v('#cMontoDirecto', Math.round((Number(c.total) - Number(c.costo_despacho || 0)) * 100) / 100);
  if (c.detalle_estado) $('#cMontoLabel').textContent = 'Total de la factura';
  v('#cCuotas', c.cuotas || 1);
  if ((c.cuotas || 1) > 1) { v('#cCuotaIni', c.cuota_inicio); cuotaInicioAMano = true; }
  if (c.obligatorio_id || c.periodo) { $('#cPeriodoWrap').classList.remove('hidden'); v('#cPeriodo', c.periodo || ''); }
  compraItems = (c.items || []).map(i => {
    const it = { producto_id: i.producto_id, producto_nombre: i.producto_nombre || '—', unidad: i.unidad || 'unidad',
      marca: i.marca || '', cantidad: Number(i.cantidad), precio_unitario: Number(i.precio_unitario), paq: false };
    if (Number(i.paquetes) > 0) Object.assign(it, { paq: true, paquetes: Number(i.paquetes), por_paquete: Number(i.por_paquete),
      precio_paquete: Math.round(Number(i.precio_unitario) * Number(i.por_paquete) * 100) / 100 });
    return it;
  });
  if (c.detalle_estado === 'pendiente') {
    // Sus productos los ingresa inventario en «Por detallar»: acá solo se edita la factura.
    $('#addProdSlot').innerHTML = '<p class="muted">📥 Los productos de esta factura los ingresa inventario en «Por detallar».</p>';
  }
  const volver = () => { compraEditando = null; irTab('historial'); };
  $('#cCancelarEd').onclick = volver;
  $('#cCancelarEd2').onclick = volver;
}

// Cuotas o cheques: el gasto se reparte en N meses desde la primera cuota.
let ultimoTotalCLP = 0;
const MESES_CORTOS = ['ene', 'feb', 'mar', 'abr', 'may', 'jun', 'jul', 'ago', 'sep', 'oct', 'nov', 'dic'];
const mesCorto = p => `${MESES_CORTOS[+p.slice(5, 7) - 1]} ${p.slice(2, 4)}`;
function sumarMes(p, k) {
  const m = +p.slice(5, 7) - 1 + k, a = +p.slice(0, 4) + Math.floor(m / 12);
  return `${a}-${String(m % 12 + 1).padStart(2, '0')}`;
}
function pintarCuotas() {
  const inp = $('#cCuotas'); if (!inp) return;
  const n = Math.floor(Number(inp.value) || 1);
  const wrap = $('#cCuotaIniWrap'), ini = $('#cCuotaIni'), nota = $('#cCuotasNota');
  wrap.classList.toggle('hidden', n <= 1);
  if (n <= 1) { nota.textContent = '1 = pago único: todo el gasto cuenta en el mes de la compra.'; return; }
  if (!cuotaInicioAMano || !ini.value) ini.value = ($('#cFecha').value || hoyChile()).slice(0, 7);
  if (n > 48) { nota.innerHTML = '<span style="color:var(--danger)">Máximo 48 cuotas.</span>'; return; }
  const p = ini.value;
  const monto = ultimoTotalCLP > 0 ? ` de <b>${clp(ultimoTotalCLP / n)}</b>` : '';
  nota.innerHTML = `${n} cuotas${monto} · ${p ? `de <b>${mesCorto(p)}</b> a <b>${mesCorto(sumarMes(p, n - 1))}</b>` : ''}<br>
    En Reportes y KPIs el gasto se reparte en esos meses.`;
}

// Propone el dólar observado (Banco Central) del día de la compra. No pisa el valor
// si la persona ya lo escribió a mano, y si la consulta falla deja el campo libre
// (nunca bloquea: se puede escribir el tipo de cambio igual).
async function autocompletarDolar() {
  const campo = $('#cTipoCambio'), nota = $('#cTCNota');
  if (!campo || tcEditadoAMano) return;
  nota.textContent = 'Buscando el dólar observado…';
  try {
    const j = await api('/api/compras/dolar?fecha=' + encodeURIComponent($('#cFecha').value || ''));
    if (j.ok && j.valor) {
      campo.value = j.valor;
      nota.innerHTML = j.exacto
        ? `Dólar observado del ${esc(j.fecha)} · puedes cambiarlo`
        : `Ese día no tuvo publicación (fin de semana o feriado): se usó el del <b>${esc(j.fecha)}</b>`;
      recalcTotal();
    } else {
      nota.textContent = 'No se pudo obtener el dólar del día — escríbelo a mano.';
    }
  } catch {
    nota.textContent = 'No se pudo obtener el dólar del día — escríbelo a mano.';
  }
}

function agregarItem(prod) { sumarUno(compraItems, prod); pintarItems(); }

/* ── Filas de productos: las comparten Nueva compra y Por detallar ──
   Un producto puede venir en paquetes («2 paquetes de 30 a $15.000 el paquete»). Se anota
   así, pero el stock y el precio quedan por UNIDAD (60 unidades a $500): el mismo producto
   comprado una vez en paquetes de 10 y otra de 30 sigue siendo uno solo, y los precios se
   comparan entre sí. La cuenta definitiva la hace el servidor (_normalizar_items). */
const SE_CUENTA_EN_PAQ = ['caja', 'paquete', 'set'];
const fmtN = n => Number(n || 0).toLocaleString('es-CL', { maximumFractionDigits: 2 });
const subItem = it => it.paq ? (it.paquetes || 0) * (it.precio_paquete || 0) : it.cantidad * it.precio_unitario;
function sincPaq(it) {
  if (!it.paq) return;
  it.cantidad = (it.paquetes || 0) * (it.por_paquete || 0);
  it.precio_unitario = it.por_paquete ? (it.precio_paquete || 0) / it.por_paquete : 0;
}
function nuevoItem(prod) {
  const ult = prod.ultima_compra || {};
  const it = { producto_id: prod.id, producto_nombre: prod.nombre, unidad: prod.unidad || 'unidad',
    marca: prod.marca || ult.marca || '', cantidad: 1, precio_unitario: ult.precio_unitario || 0, paq: false };
  const por = Number(prod.por_paquete) || 0;          // si la última vez vino en paquetes
  if (por > 0) Object.assign(it, { paq: true, paquetes: 1, por_paquete: por,
    precio_paquete: Math.round((ult.precio_unitario || 0) * por) });
  sincPaq(it);
  return it;
}
function sumarUno(lista, prod) {
  const ya = lista.find(i => i.producto_id === prod.id);
  if (!ya) { lista.push(nuevoItem(prod)); return; }
  if (ya.paq) ya.paquetes = (ya.paquetes || 0) + 1; else ya.cantidad++;
  sincPaq(ya);
}
const itemApi = i => i.paq
  ? { producto_id: i.producto_id, marca: i.marca || '', paquetes: i.paquetes, por_paquete: i.por_paquete, precio_paquete: i.precio_paquete }
  : { producto_id: i.producto_id, marca: i.marca || '', cantidad: i.cantidad, precio_unitario: i.precio_unitario };
const enUnidades = u => ({ unidad: 'unidades', par: 'pares' })[u] || (/s$/.test(u) ? u : u + 's');
const resumenPaq = (it, mon) =>
  `= <b>${fmtN(it.cantidad)} ${esc(enUnidades(it.unidad))}</b> a ${money(it.precio_unitario, mon)} c/u`;
const avisoPaq = (it, i) => `⚠️ Este producto se cuenta en «${esc(it.unidad)}»: esta compra sumará
  <span data-cuenta>${fmtN(it.cantidad)}</span> ${esc(enUnidades(it.unidad))} al stock. Si cada paquete trae unidades sueltas,
  <a href="#" data-aunidad="${i}">pásalo a contarse por unidad</a>.`;

// lista: compraItems o detItems · alCambiar: recalcula totales · repintar: vuelve a
// dibujar todo (al agregar/quitar filas o activar «en paquetes»).
function pintarFilas(lista, box, { alCambiar, repintar, mon = 'CLP' }) {
  box.innerHTML = lista.map((it, i) => `
    <div class="item-row" data-fila="${i}">
      <div>${esc(it.producto_nombre)} <span class="muted" style="font-size:12px">(${esc(it.unidad)})</span>
        <label class="paq-tog"><input type="checkbox" data-paq="${i}" ${it.paq ? 'checked' : ''}> 📦 viene en paquetes</label></div>
      <input class="marca" type="text" placeholder="Marca" value="${esc(it.marca || '')}" data-i="${i}" data-k="marca">
      <input type="number" min="0" step="any" value="${it.paq ? +it.cantidad.toFixed(2) : it.cantidad}" data-i="${i}" data-k="cantidad"
        ${it.paq ? 'disabled title="Se calcula: paquetes × lo que trae cada uno"' : ''}>
      <input type="number" min="0" step="any" value="${it.paq ? +it.precio_unitario.toFixed(2) : it.precio_unitario}" data-i="${i}" data-k="precio_unitario"
        ${it.paq ? 'disabled title="Se calcula: precio del paquete ÷ lo que trae"' : ''}>
      <div class="sub">${money(subItem(it), mon)}</div>
      <div class="item-x" data-del="${i}">✕</div>
    </div>
    ${it.paq ? `<div class="paq-line" data-linea="${i}">
      <input type="number" min="0" step="any" value="${it.paquetes || ''}" data-i="${i}" data-k="paquetes"> paquete(s) de
      <input type="number" min="0" step="any" value="${it.por_paquete || ''}" placeholder="¿cuántas?" data-i="${i}" data-k="por_paquete">
      ${esc(enUnidades(it.unidad))} a
      <input type="number" min="0" step="any" value="${it.precio_paquete || ''}" data-i="${i}" data-k="precio_paquete"> el paquete
      <span class="muted" data-res>${resumenPaq(it, mon)}</span>
      ${SE_CUENTA_EN_PAQ.includes(it.unidad) ? `<div class="paq-aviso">${avisoPaq(it, i)}</div>` : ''}
    </div>` : ''}`).join('');
  box.querySelectorAll('input[data-k]').forEach(inp => inp.oninput = () => {
    const i = inp.dataset.i, it = lista[i], k = inp.dataset.k;
    it[k] = k === 'marca' ? inp.value : (Number(inp.value) || 0);
    if (k === 'marca') return;
    sincPaq(it);
    const fila = box.querySelector(`.item-row[data-fila="${i}"]`);
    if (it.paq) {
      fila.querySelector('[data-k=cantidad]').value = +it.cantidad.toFixed(2);
      fila.querySelector('[data-k=precio_unitario]').value = +it.precio_unitario.toFixed(2);
      const linea = box.querySelector(`[data-linea="${i}"]`);
      linea.querySelector('[data-res]').innerHTML = resumenPaq(it, mon);
      const cuenta = linea.querySelector('[data-cuenta]'); if (cuenta) cuenta.textContent = fmtN(it.cantidad);
    }
    fila.querySelector('.sub').textContent = money(subItem(it), mon);
    alCambiar();
  });
  box.querySelectorAll('[data-paq]').forEach(cb => cb.onchange = () => {
    const it = lista[cb.dataset.paq];
    if (cb.checked) {
      const por = it.por_paquete || Number((CACHE.productos.find(p => p.id === it.producto_id) || {}).por_paquete) || 0;
      Object.assign(it, { paq: true, paquetes: it.paquetes || 1, por_paquete: por,
        precio_paquete: por ? Math.round(it.precio_unitario * por) : 0 });
      sincPaq(it);
    } else it.paq = false;                 // queda en unidades, con lo ya calculado
    repintar();
  });
  box.querySelectorAll('[data-del]').forEach(x => x.onclick = () => { lista.splice(+x.dataset.del, 1); repintar(); });
  box.querySelectorAll('[data-aunidad]').forEach(a => a.onclick = e => {
    e.preventDefault(); pasarAUnidad(lista[a.dataset.aunidad], repintar);
  });
}

// Un producto que se contaba en cajas o paquetes pasa a contarse por unidad suelta. Su
// stock se fija con un conteo, porque «3 cajas» no se puede traducir solo a unidades.
function pasarAUnidad(it, alTerminar) {
  const prod = CACHE.productos.find(p => p.id === it.producto_id) || {};
  const m = modal(`<h3>Contar «${esc(it.producto_nombre)}» por unidad</h3>
    <p class="muted" style="margin-bottom:12px">Hoy se cuenta en <b>${esc(it.unidad)}</b> y el stock dice
      <b>${fmtN(prod.stock_actual)} ${esc(enUnidades(it.unidad))}</b>. Desde ahora se contará por unidad suelta.
      Para que el stock quede bien, cuenta cuántas unidades sueltas hay hoy en total (sin contar esta compra).</p>
    <div class="field" style="max-width:220px"><label>Unidades que hay hoy</label><input id="auCant" type="number" min="0" step="any"></div>
    <div class="flex" style="margin-top:6px"><div class="spacer"></div>
      <button class="btn ghost" onclick="document.getElementById('modalRoot').innerHTML=''">Cancelar</button>
      <button class="btn gold" id="auOk">Pasar a unidad</button></div>`);
  m.querySelector('#auCant').focus();
  m.querySelector('#auOk').onclick = async () => {
    const txt = m.querySelector('#auCant').value, cant = Number(txt);
    if (txt === '' || !(cant >= 0)) return toast('Ingresa cuántas unidades hay hoy (0 si no queda ninguna)', 'err');
    try {
      await api('/api/compras/productos/actualizar', { method: 'POST', body: { id: it.producto_id, unidad: 'unidad' } });
      await api('/api/compras/movimiento', { method: 'POST', body: { producto_id: it.producto_id, tipo: 'ajuste',
        cantidad: cant, motivo: `Pasa a contarse por unidad (antes en ${it.unidad})` } });
      const antes = it.unidad;
      it.unidad = 'unidad'; prod.unidad = 'unidad'; prod.stock_actual = cant;
      closeModal(); toast(`Listo: se cuenta por unidad (antes en ${antes}) · stock ${fmtN(cant)} ✓`, 'ok');
      alTerminar();
    } catch (e) { toast(e.message, 'err'); }
  };
}
function pintarItems() {
  const box = $('#itemsBox'); if (!box) return;
  const hayItems = compraItems.length > 0;
  $('#itemsEmpty').classList.toggle('hidden', hayItems);
  // el monto directo solo aplica cuando NO hay productos
  const mw = $('#montoDirectoWrap'); if (mw) mw.classList.toggle('hidden', hayItems && !compraEditando?.detalle_estado);
  // los campos de recurrencia (día de cobro, indefinido/hasta fecha) solo tienen
  // sentido para un gasto sin productos marcado "recurrente" (suscripción/servicio)
  const rb = $('#recurBox');
  if (rb) rb.classList.toggle('hidden', hayItems || $('#cTipoGasto')?.value !== 'recurrente' || !!compraEditando);
  // Un cargo recurrente nuevo es una plantilla mensual: no lleva cuotas.
  const cr = $('#cuotasRow');
  if (cr) cr.classList.toggle('hidden', !compraEditando && !hayItems && $('#cTipoGasto')?.value === 'recurrente');
  // "Los productos los ingresa otra persona": solo sin productos y si no es un cargo
  // recurrente (un cargo mensual no trae productos que contar).
  const dw = $('#detWrap');
  if (dw) dw.classList.toggle('hidden', hayItems || $('#cTipoGasto')?.value === 'recurrente' || !!compraEditando);
  pintarFilas(compraItems, box, { alCambiar: recalcTotal, repintar: pintarItems, mon: $('#cMoneda')?.value || 'CLP' });
  recalcTotal();
}
function recalcTotal() {
  const el = $('#cTotal'); if (!el) return;
  const moneda = $('#cMoneda')?.value || 'CLP';
  const despacho = Number($('#cDespacho')?.value) || 0;
  const base = compraItems.length && !compraEditando?.detalle_estado
    ? compraItems.reduce((a, it) => a + subItem(it), 0)
    : (Number($('#cMontoDirecto')?.value) || 0);
  const total = base + despacho;                 // en la moneda de la compra
  const importacion = Number($('#cImportacion')?.value) || 0;
  if (moneda === 'USD') {
    const tc = Number($('#cTipoCambio')?.value) || 0;
    ultimoTotalCLP = tc > 0 ? total * tc + importacion : 0;
    el.innerHTML = money(total, 'USD') + (tc > 0
      ? `<div style="font-size:13px;color:var(--text-mid);font-weight:600">≈ ${clp(total * tc + importacion)}</div>`
      : `<div style="font-size:12px;color:var(--danger);font-weight:600">falta tipo de cambio</div>`);
  } else {
    ultimoTotalCLP = total + importacion;
    el.textContent = clp(total + importacion);
  }
  pintarCuotas();
}

async function subirFoto(e) {
  const file = e.target.files[0]; if (!file) return;
  try {
    let blob = file;
    if (file.type.startsWith('image/')) blob = await downscale(file);
    const fd = new FormData(); fd.append('file', blob, file.name || 'factura.jpg');
    const j = await api('/api/compras/foto', { method: 'POST', body: fd });
    compraFoto = j.foto_path; toast('Foto adjuntada ✓', 'ok');
  } catch (err) { toast(err.message, 'err'); }
}
function downscale(file, max = 1600, q = 0.72) {
  return new Promise(res => {
    const img = new Image();
    img.onload = () => {
      let { width: w, height: h } = img;
      if (w > max || h > max) { const r = Math.min(max / w, max / h); w = w * r | 0; h = h * r | 0; }
      const c = document.createElement('canvas'); c.width = w; c.height = h;
      c.getContext('2d').drawImage(img, 0, 0, w, h);
      c.toBlob(b => res(b || file), 'image/jpeg', q);
    };
    img.onerror = () => res(file);
    img.src = URL.createObjectURL(file);
  });
}

async function guardarCompra() {
  const montoDirecto = Number($('#cMontoDirecto')?.value) || 0;
  const ed = compraEditando;
  if ((!compraItems.length || ed?.detalle_estado) && montoDirecto <= 0)
    return toast(ed?.detalle_estado ? 'Ingresa el total de la factura' : 'Agrega productos o ingresa un monto directo', 'err');
  const cuotas = Math.floor(Number($('#cCuotas')?.value) || 1);
  if (cuotas < 1 || cuotas > 48) return toast('Las cuotas van de 1 a 48', 'err');
  const moneda = $('#cMoneda').value;
  const tipoCambio = moneda === 'USD' ? (Number($('#cTipoCambio').value) || 0) : 1;
  if (moneda === 'USD' && tipoCambio <= 0)
    return toast('Ingresa el tipo de cambio (CLP por dólar)', 'err');
  const esRecurrente = $('#cTipoGasto').value === 'recurrente' && !compraItems.length && !ed;

  if (esRecurrente) {
    const nombre = $('#rNombre').value.trim();
    const diaMes = Number($('#rDiaMes').value) || 0;
    if (!nombre) return toast('Ponle un nombre al cargo recurrente', 'err');
    if (diaMes < 1 || diaMes > 31) return toast('El día del mes debe ser entre 1 y 31', 'err');
    const fechaFin = $('#rHasta').value === 'fecha' ? $('#rFechaFin').value : null;
    if ($('#rHasta').value === 'fecha' && !fechaFin) return toast('Ingresa la fecha de término', 'err');
    const body = { nombre, proveedor_id: compraProvId, categoria_id: $('#cCategoria').value || null,
      monto: montoDirecto, moneda, tipo_cambio: tipoCambio, forma_pago: $('#cPago').value,
      dia_mes: diaMes, fecha_inicio: $('#cFecha').value, fecha_fin: fechaFin,
      foto_path: compraFoto, notas: $('#cNotas').value };
    try {
      const j = await api('/api/compras/suscripciones', { method: 'POST', body });
      toast(j.compra_id ? `Cargo recurrente creado y cobrado este mes ✓` : `Cargo recurrente creado — se cobrará el día ${diaMes} ✓`, 'ok');
      await recargarCaches(); refrescarPendientesBadge(); RENDER.compras();
    } catch (e) { toast(e.message, 'err'); }
    return;
  }

  const cab = {
    fecha: $('#cFecha').value, proveedor_id: compraProvId, tipo_doc: $('#cTipoDoc').value,
    nro_doc: $('#cNroDoc').value, forma_pago: $('#cPago').value, tipo_gasto: $('#cTipoGasto').value,
    categoria_id: $('#cCategoria').value || null, foto_path: compraFoto, notas: $('#cNotas').value,
    moneda, tipo_cambio: tipoCambio,
    costo_despacho: Number($('#cDespacho').value) || 0,
    costo_importacion: Number($('#cImportacion').value) || 0,
    total: compraItems.length && !ed?.detalle_estado ? undefined : montoDirecto,
    cuotas, cuota_inicio: cuotas > 1 ? $('#cCuotaIni').value : null
  };
  if (ed) {
    if (!$('#cPeriodoWrap').classList.contains('hidden')) cab.periodo = $('#cPeriodo').value;
    const items = ed.detalle_estado === 'pendiente' ? [] : compraItems.map(itemApi);
    try {
      const r = await api('/api/compras/compras/editar', { method: 'POST', body: { id: ed.id, cabecera: cab, items } });
      toast(`Compra #${ed.id} actualizada · Total ${clp(r.total_clp)}${r.stock === 'ajustado' ? ' · stock ajustado' : ''} ✓`, 'ok');
      compraEditando = null;
      await recargarCaches(); refrescarPendientesBadge(); irTab('historial');
    } catch (e) { toast(e.message, 'err'); }
    return;
  }
  const detPend = !compraItems.length && $('#cDetPend')?.checked && !$('#detWrap').classList.contains('hidden');
  if (detPend) { cab.detalle_pendiente = true; cab.detalle_nota = $('#cDetNota').value; }
  const items = compraItems.map(itemApi);
  try {
    const j = await api('/api/compras/compras', { method: 'POST', body: { cabecera: cab, items } });
    toast(detPend ? 'Factura #' + j.id + ' guardada · quedó esperando sus productos en 📥 Por detallar ✓'
                  : 'Compra #' + j.id + ' guardada ✓', 'ok');
    await recargarCaches(); refrescarPendientesBadge(); refrescarBadgeDet(); RENDER.compras();
  } catch (e) { toast(e.message, 'err'); }
}

async function modalNuevoProducto(nombreInicial = '') {
  return new Promise(resolve => {
    const m = modal(`
      <h3>Nuevo producto</h3>
      <div class="field"><label>Nombre</label><input id="npNombre" value="${esc(nombreInicial)}"></div>
      <div class="row c2">
        <div class="field"><label>Categoría producto</label><input id="npCat" placeholder="Ej: Insumo clínico"></div>
        <div class="field"><label>Unidad</label><select id="npUnidad">
          ${['unidad','caja','paquete','litro','kilo','metro','par','set'].map(u => `<option>${u}</option>`).join('')}</select></div>
      </div>
      <div class="row c2">
        <div class="field"><label>Stock inicial</label><input id="npStock" type="number" value="0" step="any"></div>
        <div class="field"><label>Stock mínimo (alerta)</label><input id="npMin" type="number" value="0" step="any"></div>
      </div>
      <div class="flex" style="margin-top:6px"><div class="spacer"></div>
        <button class="btn ghost" id="npCancel">Cancelar</button>
        <button class="btn gold" id="npOk">Crear</button></div>
    `);
    m.querySelector('#npNombre').focus();
    m.querySelector('#npCancel').onclick = () => { closeModal(); resolve(null); };
    m.querySelector('#npOk').onclick = async () => {
      try {
        const body = { nombre: m.querySelector('#npNombre').value, categoria_prod: m.querySelector('#npCat').value,
          unidad: m.querySelector('#npUnidad').value, stock_inicial: Number(m.querySelector('#npStock').value) || 0,
          stock_minimo: Number(m.querySelector('#npMin').value) || 0 };
        const j = await api('/api/compras/productos', { method: 'POST', body });
        const nuevo = { id: j.id, nombre: body.nombre, unidad: body.unidad, stock_actual: body.stock_inicial, ultima_compra: null };
        CACHE.productos.push(nuevo); closeModal(); toast('Producto creado ✓', 'ok'); resolve(nuevo);
      } catch (e) { toast(e.message, 'err'); }
    };
  });
}

/* ══════════════════ TAB: POR DETALLAR ══════════════════
   Factura en dos manos: alguien ingresa la factura (total, forma de pago) sin
   productos, y quien lleva el inventario ingresa acá sus productos. El total que
   manda es el de la factura; acá solo se avisa si los productos no suman lo mismo. */
let detCompra = null, detItems = [];

RENDER.detallar = async () => {
  detCompra = null; detItems = [];
  const s = $('#tab-detallar');
  s.innerHTML = `<div class="card"><h2>📥 Facturas por detallar</h2>
    <div class="sub">Facturas que ya se ingresaron con su total y forma de pago, y esperan que alguien registre
      sus productos para el stock y el historial de precios.</div>
    <div class="tablewrap"><table id="detTabla"><tr><td class="muted">Cargando…</td></tr></table></div></div>`;
  try {
    const { compras } = await api('/api/compras/por-detallar');
    actualizarBadgeDet(compras.length);
    $('#detTabla').innerHTML = `<tr><th>Fecha</th><th>Proveedor</th><th>Doc</th><th class="num">Total factura</th><th>Ingresada por</th><th>Nota</th><th></th></tr>` +
      (compras.length ? compras.map(c => `<tr>
        <td>${esc(c.fecha)}</td><td>${esc(c.proveedor_nombre || '—')}</td>
        <td>${esc(c.tipo_doc || '')} ${esc(c.nro_doc || '')}</td>
        <td class="num">${money(c.total, c.moneda || 'CLP')}</td>
        <td class="muted">${esc(c.registrado_por_nombre || '—')}</td>
        <td class="muted">${esc(c.detalle_nota || '')}</td>
        <td class="right"><button class="btn gold sm" data-det="${c.id}">Ingresar productos</button></td></tr>`).join('')
      : `<tr><td colspan="7" class="empty">No hay facturas esperando sus productos. 🎉</td></tr>`);
    $$('#detTabla [data-det]').forEach(b => b.onclick = () => abrirDetalle(Number(b.dataset.det)));
  } catch (e) { toast(e.message, 'err'); }
};

async function abrirDetalle(id) {
  let c;
  try { c = (await api('/api/compras/compras/' + id)).compra; } catch (e) { return toast(e.message, 'err'); }
  if (c.detalle_estado !== 'pendiente') { toast('Esta factura ya tiene sus productos', 'err'); return RENDER.detallar(); }
  detCompra = c; detItems = [];
  const mon = c.moneda || 'CLP';
  const s = $('#tab-detallar');
  s.innerHTML = `
    <div class="card">
      <div class="flex"><h2 style="margin:0">📥 Factura #${c.id}</h2><div class="spacer"></div>
        <button class="btn ghost sm" id="detVolver">← Volver a la lista</button></div>
      <p class="muted" style="margin-top:8px">${esc(c.fecha)} · <b>${esc(c.proveedor_nombre || 'sin proveedor')}</b> ·
        ${esc(c.tipo_doc || '')} ${esc(c.nro_doc || '')} · ${esc(c.categoria_nombre || 'sin categoría')}</p>
      <p class="muted">Total de la factura: <b>${money(c.total, mon)}</b>${mon === 'USD' ? ` (${clp(c.total_clp)})` : ''}
        · ingresada por ${esc(c.registrado_por_nombre || '—')}</p>
      ${c.detalle_nota ? `<p class="muted">📝 ${esc(c.detalle_nota)}</p>` : ''}
      ${c.foto_path ? `<p><a href="${API}/api/compras/foto/${encodeURIComponent(c.foto_path)}" target="_blank">📎 Ver la factura adjunta</a></p>` : ''}
    </div>
    <div class="card">
      <h2>Productos de la factura</h2>
      <div class="sub">Busca cada producto (si no existe, créalo) y anota la cantidad y el precio unitario que dice la factura.</div>
      <div id="detProdSlot" class="field"></div>
      <div class="item-row item-head"><div>Producto</div><div>Marca</div><div>Cant.</div><div>Precio unit.</div><div class="right">Subtotal</div><div></div></div>
      <div id="detItemsBox"></div>
      <div id="detItemsEmpty" class="empty">Aún no agregas productos.</div>
      <div id="detCuadre" style="margin-top:12px;padding:12px;border-radius:10px;background:var(--light-bg)"></div>
      <div class="flex" style="margin-top:12px"><div class="spacer"></div>
        <button class="btn gold" id="detGuardar">✅ Guardar productos</button></div>
    </div>`;
  $('#detVolver').onclick = () => RENDER.detallar();
  const bus = buscador({
    items: CACHE.productos, placeholder: 'Buscar o crear producto…',
    onPick: it => { agregarDet(it); bus.reset(); },
    onCrear: async txt => { const p = await modalNuevoProducto(txt); if (p) { agregarDet(p); bus.reset(); } return null; }
  });
  $('#detProdSlot').appendChild(bus.wrap);
  $('#detGuardar').onclick = guardarDetalle;
  pintarDet();
}

function agregarDet(prod) { sumarUno(detItems, prod); pintarDet(); }

function pintarDet() {
  const box = $('#detItemsBox'); if (!box) return;
  $('#detItemsEmpty').classList.toggle('hidden', detItems.length > 0);
  pintarFilas(detItems, box, { alCambiar: pintarCuadre, repintar: pintarDet, mon: detCompra?.moneda || 'CLP' });
  pintarCuadre();
}

// Total de la factura vs suma de productos. Solo avisa: el total que manda es el de
// la factura. La diferencia más común es el IVA (precios netos en la factura).
function pintarCuadre() {
  const el = $('#detCuadre'); if (!el || !detCompra) return;
  const mon = detCompra.moneda || 'CLP';
  const total = (Number(detCompra.total) || 0) - (Number(detCompra.costo_despacho) || 0);
  const suma = detItems.reduce((a, it) => a + subItem(it), 0);
  const dif = total - suma;
  const tol = Math.max(2, total * 0.005);           // redondeos de la factura
  let msg;
  if (!detItems.length) msg = '';
  else if (Math.abs(dif) <= tol) msg = '<span style="color:var(--ok)">✓ Los productos suman el total de la factura.</span>';
  else if (Math.abs(suma * 1.19 - total) <= Math.max(tol, total * 0.01))
    msg = '<span style="color:var(--ok)">✓ La diferencia es el IVA (los precios están sin IVA).</span>';
  else if (dif > 0) msg = '<span style="color:var(--warn)">Faltan ' + money(dif, mon) + ' para llegar al total: ¿falta algún producto?</span>';
  else msg = '<span style="color:var(--warn)">Los productos suman ' + money(-dif, mon) + ' más que la factura: revisa cantidades y precios.</span>';
  el.innerHTML = `<div class="flex wrap" style="gap:18px">
      <div>Total factura${detCompra.costo_despacho ? ' (sin despacho)' : ''}: <b>${money(total, mon)}</b></div>
      <div>Suma de productos: <b>${money(suma, mon)}</b></div>
      <div>Diferencia: <b>${money(dif, mon)}</b></div></div>
    ${msg ? `<div style="margin-top:6px">${msg}</div>` : ''}
    <div class="muted" style="font-size:12px;margin-top:4px">El total que queda registrado es el de la factura; esto es solo para revisar.</div>`;
}

async function guardarDetalle() {
  if (!detItems.length) return toast('Agrega al menos un producto', 'err');
  if (detItems.some(it => !(it.cantidad > 0))) return toast('Cada producto necesita una cantidad mayor que 0', 'err');
  const btn = $('#detGuardar'); btn.disabled = true;     // evita el doble clic
  try {
    const r = await api('/api/compras/compras/detallar', { method: 'POST', body: {
      id: detCompra.id,
      items: detItems.map(itemApi) } });
    toast(r.items + ' producto(s) ingresado(s) · stock actualizado ✓', 'ok');
    await recargarCaches(); refrescarPendientesBadge(); RENDER.detallar();
  } catch (e) { btn.disabled = false; toast(e.message, 'err'); }
}

/* ══════════════════ TAB: HISTORIAL ══════════════════ */
RENDER.historial = async () => {
  const s = $('#tab-historial');
  s.innerHTML = `
    <div class="card">
      <h2>Historial de compras</h2>
      <div class="row c4" style="margin-bottom:14px">
        <div class="field"><label>Desde</label><input type="date" id="hDesde"></div>
        <div class="field"><label>Hasta</label><input type="date" id="hHasta"></div>
        <div class="field"><label>Proveedor</label><select id="hProv"><option value="">Todos</option>${CACHE.proveedores.map(p => `<option value="${p.id}">${esc(p.nombre)}</option>`).join('')}</select></div>
        <div class="field"><label>Tipo</label><select id="hTipo"><option value="">Todos</option><option value="fijo">Fijo</option><option value="variable">Variable</option><option value="recurrente">Recurrente</option></select></div>
      </div>
      <div class="row c4" style="margin-bottom:14px">
        <div class="field"><label>Forma de pago</label><select id="hPago"><option value="">Todas</option>
          <option value="tarjetas">💳 Todas las tarjetas de crédito</option>
          ${FORMAS_PAGO.map(([v, l]) => `<option value="${v}">${l}</option>`).join('')}
          <option value="credito">${PAGO_LEGADO.credito}</option></select></div>
      </div>
      <div class="flex wrap" style="gap:6px">
        <button class="btn ghost sm" id="hFiltrar">Filtrar</button>
        <button class="btn ghost sm" data-hper="mes">Este mes</button>
        <button class="btn ghost sm" data-hper="mes_ant">Mes anterior</button>
      </div>
      <div id="hResumen" class="muted" style="margin-top:10px"></div>
      <div class="tablewrap" style="margin-top:14px"><table id="hTabla"></table></div>
    </div>`;
  const cargar = async () => {
    const q = new URLSearchParams();
    if ($('#hDesde').value) q.set('desde', $('#hDesde').value);
    if ($('#hHasta').value) q.set('hasta', $('#hHasta').value);
    if ($('#hProv').value) q.set('proveedor_id', $('#hProv').value);
    if ($('#hTipo').value) q.set('tipo_gasto', $('#hTipo').value);
    if ($('#hPago').value) q.set('forma_pago', $('#hPago').value);
    try {
      const j = await api('/api/compras/compras?' + q);
      // Total de lo filtrado: con una tarjeta y un mes elegidos, es el número que se
      // compara contra la cartola del banco.
      // Un duplicado no es un pago real (ya está anotado en otra compra): no suma. Las
      // inversiones y los ahorros sí salieron de la cuenta, así que cuentan para la cartola.
      // Una compra en cuotas suma solo las cuotas que caen en el período (monto_periodo).
      const suma = j.compras.filter(c => (c.naturaleza || 'gasto') !== 'duplicado')
        .reduce((a, c) => a + montoFila(c), 0);
      const cortada = j.compras.length >= 200 && !q.get('desde') && !q.get('forma_pago');
      // Inventario: ve solo los últimos meses y sin el total (lo decide el servidor).
      if (j.desde_minimo) {
        $('#hDesde').min = j.desde_minimo;
        if (!$('#hDesde').value || $('#hDesde').value < j.desde_minimo) $('#hDesde').value = j.desde_minimo;
        $('#hResumen').innerHTML = `Se muestran las compras desde el <b>${esc(fechaCorta(j.desde_minimo))}</b> (últimos 2 meses).`;
      } else $('#hResumen').innerHTML = j.compras.length
        ? `<b>${j.compras.length}</b> compra(s) · total <b>${clp(suma)}</b>` +
          (cortada ? ' <span class="muted">(solo las últimas 200 — elige un período o una tarjeta para ver el total completo)</span>' : '')
        : '';
      $('#hTabla').innerHTML = `<tr><th>Fecha</th><th>Proveedor</th><th>Doc</th><th>Categoría</th><th>Pago</th><th>Tipo</th><th class="num">Total</th><th></th></tr>` +
        (j.compras.length ? j.compras.map(c => `<tr>
          <td style="white-space:nowrap">${esc(fechaCorta(c.fecha))}</td><td>${esc(c.proveedor_nombre || '—')}</td>
          <td>${esc(c.tipo_doc || '')} ${esc(c.nro_doc || '')}</td>
          <td>${esc(c.categoria_nombre || '—')}</td>
          <td class="muted">${esc(labelPago(c.forma_pago))}</td>
          <td><span class="pill ${c.tipo_gasto}">${c.tipo_gasto}</span>${c.detalle_estado === 'pendiente'
            ? ' <span class="pill low" title="Falta que inventario ingrese sus productos">📥 sin productos</span>' : ''}${pillNaturaleza(c)}${c.moneda === 'USD' ? ' <span class="pill" style="background:#EBF8FF;color:#2B6CB0">USD</span>' : ''}</td>
          <td class="num">${clp(montoFila(c))}${(c.cuotas || 1) > 1 ? `<div class="muted" style="font-size:11px;white-space:nowrap"
            title="Pagada en ${c.cuotas} cuotas o cheques">cuota ${(c.cuotas_periodo || []).join(', ')}/${c.cuotas} · total ${clp(c.total_clp || c.total)}</div>` : ''}</td>
          <td><button class="btn ghost sm" data-ver="${c.id}">Ver</button></td></tr>`).join('')
          : `<tr><td colspan="8" class="empty">Sin compras en el período.</td></tr>`);
      $$('#hTabla [data-ver]').forEach(b => b.onclick = () => verCompra(b.dataset.ver));
    } catch (e) { toast(e.message, 'err'); }
  };
  // Botones de período (mismo cálculo que Reportes: rangoPeriodo, en hora de Chile).
  const marcar = k => $$('#tab-historial [data-hper]').forEach(b => {
    b.classList.toggle('gold', b.dataset.hper === k); b.classList.toggle('ghost', b.dataset.hper !== k); });
  $$('#tab-historial [data-hper]').forEach(b => b.onclick = () => {
    const [d, h] = rangoPeriodo(b.dataset.hper);
    $('#hDesde').value = d; $('#hHasta').value = h; marcar(b.dataset.hper); cargar();
  });
  $('#hFiltrar').onclick = () => { marcar(''); cargar(); };
  cargar();
};

const montoFila = c => c.monto_periodo != null ? Number(c.monto_periodo) : (Number(c.total_clp) || Number(c.total) || 0);

async function verCompra(id) {
  try {
    const j = await api('/api/compras/compras/' + id); const c = j.compra;
    const foto = c.foto_path ? `<p style="margin-top:10px"><a href="${API}/api/compras/foto/${encodeURIComponent(c.foto_path)}" target="_blank">📎 Ver documento adjunto</a></p>` : '';
    const mon = c.moneda || 'CLP';
    const costos = [];
    if (c.costo_despacho) costos.push(`Despacho: ${money(c.costo_despacho, mon)}`);
    if (c.costo_importacion) costos.push(`Importación: ${clp(c.costo_importacion)}`);
    if (mon === 'USD') costos.push(`Tipo cambio: ${clp(c.tipo_cambio)}/USD`);
    const m = modal(`
      <h3>Compra #${c.id}${mon === 'USD' ? ' <span class="pill" style="background:#EBF8FF;color:#2B6CB0">USD</span>' : ''}</h3>
      <p class="muted">${esc(c.fecha)} · ${esc(c.proveedor_nombre || 'sin proveedor')} · ${esc(c.tipo_doc || '')} ${esc(c.nro_doc || '')}</p>
      <p class="muted" style="margin-bottom:12px">${esc(labelPago(c.forma_pago))} · <span class="pill ${c.tipo_gasto}">${c.tipo_gasto}</span> · ${esc(c.categoria_nombre || 'sin categoría')}${c.suscripcion_id ? ' · <span class="pill recurrente">🔁 generado automático</span>' : ''}</p>
      ${(c.naturaleza || 'gasto') !== 'gasto' ? `<p style="margin-bottom:10px">${pillNaturaleza(c)}
        <span class="muted">No cuenta como gasto del mes.${c.naturaleza_nota ? ' ' + esc(c.naturaleza_nota) : ''}</span></p>` : ''}
      <div class="tablewrap"><table><tr><th>Producto</th><th>Marca</th><th class="num">Cant.</th><th class="num">P. unit.</th><th class="num">Subtotal</th></tr>
        ${c.items.map(i => `<tr><td>${esc(i.producto_nombre || '—')}${puede('admin') ? ` <button class="btn ghost sm" data-item="${i.id}" title="Corregir cantidad o precio">✏️</button>` : ''}</td><td class="muted">${esc(i.marca || '—')}</td><td class="num">${i.paquetes ? `${fmtN(i.paquetes)} paq. × ${fmtN(i.por_paquete)}<div class="muted" style="font-size:11px">= ${fmtN(i.cantidad)} ${esc(enUnidades(i.unidad || 'unidad'))}</div>` : fmtN(i.cantidad)}</td><td class="num">${money(i.precio_unitario, mon)}${i.paquetes ? `<div class="muted" style="font-size:11px">${money(i.precio_unitario * i.por_paquete, mon)} el paquete</div>` : ''}</td><td class="num">${money(i.subtotal, mon)}</td></tr>`).join('')}
        ${c.items.length ? '' : `<tr><td colspan="5" class="muted">${c.detalle_estado === 'pendiente'
          ? '📥 Esperando que inventario ingrese los productos' : 'Gasto sin productos'}</td></tr>`}
        ${c.detalle_estado && c.items.length ? `<tr><td colspan="4" class="num muted">Suma de productos</td><td class="num muted">${money(c.items.reduce((a, i) => a + (Number(i.subtotal) || 0), 0), mon)}</td></tr>` : ''}
        <tr><td colspan="4" class="num">Total ${mon}</td><td class="num"><b>${money(c.total, mon)}</b></td></tr>
        ${mon === 'USD' || c.costo_importacion ? `<tr><td colspan="4" class="num"><b>Total CLP</b></td><td class="num"><b>${clp(c.total_clp || c.total)}</b></td></tr>` : ''}</table></div>
      ${costos.length ? `<p class="muted" style="margin-top:10px">${costos.join(' · ')}</p>` : ''}
      ${(c.cuotas || 1) > 1 ? `<p class="muted" style="margin-top:10px">💳 Pagada en <b>${c.cuotas} cuotas</b> de
        ${clp((c.total_clp || c.total) / c.cuotas)}, de ${mesCorto(c.cuota_inicio || c.fecha.slice(0, 7))} a
        ${mesCorto(sumarMes(c.cuota_inicio || c.fecha.slice(0, 7), c.cuotas - 1))}.</p>` : ''}
      ${c.periodo ? `<p class="muted" style="margin-top:6px">🗓️ Cubre el mes de ${esc(mesLegible(c.periodo))}.</p>` : ''}
      ${c.notas ? `<p class="muted" style="margin-top:10px">📝 ${esc(c.notas)}</p>` : ''}
      ${c.detalle_estado === 'pendiente' ? `<p class="muted" style="margin-top:10px">📥 Factura ingresada por
        ${esc(c.registrado_por_nombre || '—')}; los productos los ingresa inventario.${c.detalle_nota ? ' Nota: ' + esc(c.detalle_nota) : ''}</p>` : ''}
      ${c.detalle_estado === 'completo' ? `<p class="muted" style="margin-top:10px">📥 Factura ingresada por
        ${esc(c.registrado_por_nombre || '—')} · productos ingresados por ${esc(c.detallado_por_nombre || '—')}
        el ${esc((c.detallado_en || '').slice(0, 16).replace('T', ' '))}. El total es el de la factura.</p>` : ''}
      ${foto}
      <div class="flex" style="margin-top:16px">
        ${puede('registrar') && c.detalle_estado === 'pendiente' ? `<button class="btn gold sm" id="detIr">📥 Ingresar productos</button>` : ''}
        ${puede('editar_compras') ? `<button class="btn gold sm" id="editCompra">✏️ Editar compra</button>` : ''}
        ${puede('admin') ? `<button class="btn ghost sm" id="natCompra" title="Inversión, ahorro, duplicado…">🏷️ ¿Es gasto del mes?</button>` : ''}
        <div class="spacer"></div>
        ${puede('admin') ? `<button class="btn danger sm" id="delCompra">Eliminar</button>` : ''}
        <button class="btn ghost sm" onclick="document.getElementById('modalRoot').innerHTML=''">Cerrar</button></div>`);
    if (puede('editar_compras')) m.querySelector('#editCompra').onclick = () => editarCompra(c);
    if (puede('admin')) {
      m.querySelector('#natCompra').onclick = () => marcarNaturaleza(c);
      $$('[data-item]', m).forEach(b => b.onclick = () =>
        corregirItem(c, c.items.find(i => String(i.id) === b.dataset.item)));
    }
    const detIr = m.querySelector('#detIr');
    if (detIr) detIr.onclick = () => { closeModal(); irTab('detallar'); abrirDetalle(c.id); };
    if (puede('admin')) m.querySelector('#delCompra').onclick = async () => {
      if (!confirm('¿Eliminar la compra #' + c.id + '? Se revertirá el stock que sumó.')) return;
      try { await api('/api/compras/compras/eliminar', { method: 'POST', body: { id: c.id } });
        closeModal(); toast('Compra eliminada', 'ok'); await recargarCaches(); RENDER.historial();
      } catch (e) { toast(e.message, 'err'); }
    };
  } catch (e) { toast(e.message, 'err'); }
}

// ── Naturaleza de una compra: ¿cuenta como gasto del mes? ──
const NATURALEZAS = {
  gasto: ['Gasto del mes', ''],
  inversion: ['Inversión', 'background:#EBF8FF;color:#2B6CB0'],
  no_gasto: ['No es gasto', 'background:#F0FFF4;color:#2F855A'],
  duplicado: ['Duplicado', 'background:#FFF5F5;color:#C53030'],
};
function pillNaturaleza(c) {
  const n = c.naturaleza || 'gasto';
  if (n === 'gasto') return '';
  const [l, st] = NATURALEZAS[n] || [n, ''];
  return ` <span class="pill" style="${st}" title="${esc(c.naturaleza_nota || 'No cuenta como gasto del mes')}">${esc(l)}</span>`;
}

function marcarNaturaleza(c) {
  const actual = c.naturaleza || 'gasto';
  const m = modal(`<h3>¿Es gasto del mes? — compra #${c.id}</h3>
    <p class="muted" style="margin-bottom:12px">Solo los <b>gastos del mes</b> suman en Reportes y en el margen del panel.
      Lo demás queda en el historial, marcado, y se puede volver a cambiar.</p>
    ${Object.entries({
      gasto: 'Gasto del mes — lo normal: insumos, sueldos, arriendo, servicios.',
      inversion: 'Inversión — un equipo o mueble que se usa por años (sillón, escáner).',
      no_gasto: 'No es gasto — un ahorro, un depósito a plazo, un préstamo, un traspaso.',
      duplicado: 'Duplicado — esta misma compra ya está anotada en otra.',
    }).map(([k, t]) => `<label style="display:flex;gap:8px;margin:6px 0;cursor:pointer">
      <input type="radio" name="nat" value="${k}" ${k === actual ? 'checked' : ''}> <span>${esc(t)}</span></label>`).join('')}
    <div class="field" style="margin-top:8px"><label>Nota (por qué)</label>
      <input id="natNota" value="${esc(c.naturaleza_nota || '')}" placeholder="Ej: duplicado de la compra #123 (cuotas)"></div>
    <div class="flex" style="margin-top:6px"><div class="spacer"></div>
      <button class="btn ghost" onclick="document.getElementById('modalRoot').innerHTML=''">Cancelar</button>
      <button class="btn gold" id="natOk">Guardar</button></div>`);
  m.querySelector('#natOk').onclick = async () => {
    const naturaleza = (m.querySelector('input[name=nat]:checked') || {}).value;
    try {
      await api('/api/compras/naturaleza', { method: 'POST', body: { id: c.id, naturaleza, nota: m.querySelector('#natNota').value } });
      closeModal(); toast('Guardado ✓', 'ok');
      if (!$('#tab-historial').classList.contains('hidden')) RENDER.historial();
    } catch (e) { toast(e.message, 'err'); }
  };
}

function corregirItem(c, i) {
  if (!i) return;
  const mon = c.moneda || 'CLP';
  const m = modal(`<h3>Corregir ítem</h3>
    <p class="muted" style="margin-bottom:12px">${esc(i.producto_nombre || '')} — para un error de tipeo
      (ej. «100» cajas que eran 100 láminas en 1 caja). El total de la compra se recalcula.</p>
    <div class="row c2">
      <div class="field"><label>Cantidad</label><input id="ciCant" type="number" step="any" min="0" value="${i.cantidad}"></div>
      <div class="field"><label>Precio unitario (${mon})</label><input id="ciPrecio" type="number" step="any" min="0" value="${i.precio_unitario}"></div>
    </div>
    <div class="flex" style="margin-top:6px"><div class="spacer"></div>
      <button class="btn ghost" onclick="document.getElementById('modalRoot').innerHTML=''">Cancelar</button>
      <button class="btn gold" id="ciOk">Guardar</button></div>`);
  m.querySelector('#ciOk').onclick = async () => {
    try {
      const r = await api('/api/compras/compras/item', { method: 'POST', body: { item_id: i.id,
        cantidad: m.querySelector('#ciCant').value, precio_unitario: m.querySelector('#ciPrecio').value } });
      closeModal(); toast('Corregido · total de la compra ' + clp(r.total_clp) + ' ✓', 'ok');
      verCompra(c.id);
    } catch (e) { toast(e.message, 'err'); }
  };
}

// ── Gastos fijos del mes (solo administradores) ──
// Arriendo, gastos comunes, sueldos, PreviRed, PPM, honorarios: salen todos los meses.
// Esta pestaña dice cuáles faltan por anotar; un mes con alguno pendiente no entra al
// margen del panel de KPIs (lo decide el servidor, no este archivo).
const MESES_ES = ['enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio', 'julio', 'agosto',
  'septiembre', 'octubre', 'noviembre', 'diciembre'];
const mesLegible = p => `${MESES_ES[+p.slice(5, 7) - 1]} ${p.slice(0, 4)}`;
const mesHoyCL = () => new Intl.DateTimeFormat('en-CA', { timeZone: 'America/Santiago' }).format(new Date()).slice(0, 7);
const hoyCL = () => new Intl.DateTimeFormat('en-CA', { timeZone: 'America/Santiago' }).format(new Date());
let GF_PERIODO = null;
// Si la persona todavía no eligió mes, la pestaña salta al mes ATRASADO más antiguo: lo
// que hay que anotar casi siempre es el mes que acaba de cerrar, y partir en el mes en
// curso fue lo que hizo que los pagos de septiembre quedaran anotados como de octubre.
let GF_ELEGIDO = false;

RENDER.gastosfijos = async () => {
  const s = $('#tab-gastosfijos');
  GF_PERIODO = GF_PERIODO || mesHoyCL();
  s.innerHTML = `
    <div class="card">
      <div class="flex"><h2>🗓️ Gastos fijos del mes</h2><div class="spacer"></div>
        <input type="month" id="gfMes" value="${GF_PERIODO}" max="${mesHoyCL()}"></div>
      <p class="muted" style="margin:6px 0 12px">Lo que se paga <b>todos los meses</b>. Un gasto se da por anotado si hay
        un pago de ese proveedor en el mes. Mientras a un mes le falte alguno, ese mes <b>no entra al margen</b>
        del panel de KPIs. Si de verdad no hubo pago (o se pagó junto con otro mes), márcalo «No hubo» con una nota.</p>
      <div id="gfAtrasados"></div>
      <div class="tablewrap"><table id="gfTabla"></table></div>
    </div>
    <div class="card">
      <div class="flex"><h2>La lista</h2><div class="spacer"></div>
        <button class="btn ghost sm" id="gfNuevo">➕ Agregar gasto fijo</button></div>
      <div class="tablewrap" style="margin-top:10px"><table id="gfLista"></table></div>
    </div>`;
  $('#gfMes').onchange = e => { GF_PERIODO = e.target.value || mesHoyCL(); GF_ELEGIDO = true; cargarGastosFijos(); };
  $('#gfNuevo').onclick = () => editarGastoFijo({});
  cargarGastosFijos();
};

async function cargarGastosFijos() {
  let j;
  try { j = await api('/api/compras/gastos-fijos?periodo=' + GF_PERIODO); }
  catch (e) { return toast(e.message, 'err'); }
  actualizarBadgeFijos(j.atrasados.length);
  if (!GF_ELEGIDO && j.atrasados.length) {
    const masViejo = j.atrasados.map(a => a.periodo).sort()[0];
    GF_ELEGIDO = true;
    if (masViejo !== GF_PERIODO) { GF_PERIODO = masViejo; $('#gfMes').value = masViejo; return cargarGastosFijos(); }
  }
  // Atrasados de meses ya terminados, agrupados por mes (clic = ir a ese mes).
  const porMes = {};
  j.atrasados.forEach(a => (porMes[a.periodo] = porMes[a.periodo] || []).push(a.nombre));
  $('#gfAtrasados').innerHTML = Object.keys(porMes).length
    ? `<div style="background:#FFF5F5;border-left:3px solid #C53030;padding:10px 12px;margin-bottom:12px;border-radius:4px">
        <b>Meses ya cerrados con gastos sin anotar:</b>
        ${Object.keys(porMes).sort().map(p => `<div style="margin-top:4px"><a href="#" data-mes="${p}"><b>${esc(mesLegible(p))}</b></a>:
          ${esc(porMes[p].join(', '))}</div>`).join('')}</div>`
    : `<p style="color:#2F855A;margin-bottom:12px">✅ Todos los meses cerrados tienen sus gastos fijos anotados.</p>`;
  $$('#gfAtrasados [data-mes]').forEach(a => a.onclick = ev => {
    ev.preventDefault(); GF_PERIODO = a.dataset.mes; GF_ELEGIDO = true; $('#gfMes').value = GF_PERIODO; cargarGastosFijos(); });

  const E = {
    registrado: g => `<span class="pill" style="background:#F0FFF4;color:#2F855A">✅ anotado</span> ${clp(g.pagado)}`,
    pendiente: () => `<span class="pill" style="background:#FFF5F5;color:#C53030">⏳ falta anotar</span>`,
    omitido: g => `<span class="pill">➖ no hubo</span> <span class="muted">${esc(g.omitido_nota)}</span>`,
  };
  $('#gfTabla').innerHTML = `<tr><th>${esc(mesLegible(GF_PERIODO))}</th><th>Proveedor</th><th>Estado</th><th></th></tr>` +
    (j.estado.length ? j.estado.map((g, k) => `<tr>
      <td>${esc(g.nombre)}</td><td class="muted">${esc(g.proveedor_nombre || '—')}</td>
      <td>${E[g.estado](g)}</td>
      <td class="right">${g.estado === 'pendiente'
        ? `<button class="btn gold sm" data-anotar="${k}">Anotar pago</button> <button class="btn ghost sm" data-omitir="${k}">No hubo</button>`
        : g.estado === 'omitido' ? `<button class="btn ghost sm" data-deshacer="${k}">Deshacer</button>`
        : `<button class="btn ghost sm" data-ver="${g.pagos[0].id}">Ver</button> <button class="btn ghost sm" data-anotar="${k}" title="Otro pago del mismo mes">+</button>`}</td></tr>`).join('')
      : `<tr><td colspan="4" class="empty">No hay gastos fijos que se exijan este mes. Agrégalos abajo.</td></tr>`);
  $$('#gfTabla [data-anotar]').forEach(b => b.onclick = () => anotarGastoFijo(j.estado[b.dataset.anotar]));
  $$('#gfTabla [data-ver]').forEach(b => b.onclick = () => verCompra(b.dataset.ver));
  $$('#gfTabla [data-omitir]').forEach(b => b.onclick = async () => {
    const g = j.estado[b.dataset.omitir];
    const nota = prompt(`${g.nombre} — ${mesLegible(GF_PERIODO)}: ¿por qué no hay pago?\n(Ej: se pagó en agosto junto con julio)`);
    if (!nota) return;
    try { await api('/api/compras/gastos-fijos/omitir', { method: 'POST', body: { id: g.id, periodo: GF_PERIODO, nota } }); cargarGastosFijos(); }
    catch (e) { toast(e.message, 'err'); }
  });
  $$('#gfTabla [data-deshacer]').forEach(b => b.onclick = async () => {
    const g = j.estado[b.dataset.deshacer];
    try { await api('/api/compras/gastos-fijos/omitir', { method: 'POST', body: { id: g.id, periodo: GF_PERIODO, deshacer: true } }); cargarGastosFijos(); }
    catch (e) { toast(e.message, 'err'); }
  });

  $('#gfLista').innerHTML = `<tr><th>Gasto fijo</th><th>Proveedor</th><th>Categoría</th><th>Desde</th><th class="num">Monto de referencia</th><th></th></tr>` +
    (j.lista.length ? j.lista.map((o, k) => `<tr${o.activo ? '' : ' style="opacity:.5"'}>
      <td>${esc(o.nombre)}${o.activo ? '' : ' <span class="pill low">inactivo</span>'}</td>
      <td>${esc(o.proveedor_nombre || '—')}</td><td class="muted">${esc(o.categoria_nombre || '—')}</td>
      <td>${esc(mesLegible(o.desde))}</td><td class="num">${o.monto_ref ? clp(o.monto_ref) : '—'}</td>
      <td class="right"><button class="btn ghost sm" data-editar="${k}">Editar</button></td></tr>`).join('')
      : `<tr><td colspan="6" class="empty">Todavía no hay gastos fijos.</td></tr>`);
  $$('#gfLista [data-editar]').forEach(b => b.onclick = () => editarGastoFijo(j.lista[b.dataset.editar]));
}

function anotarGastoFijo(g) {
  const m = modal(`<h3>Anotar: ${esc(g.nombre)}</h3>
    <p class="muted" style="margin-bottom:12px">Corresponde a <b>${esc(mesLegible(GF_PERIODO))}</b> ·
      ${esc(g.proveedor_nombre || '')} · ${esc(g.categoria_nombre || 'sin categoría')}</p>
    <div class="row c2">
      <div class="field"><label>Monto (CLP)</label><input id="agMonto" type="number" min="0" step="1" value="${g.monto_sugerido || ''}"></div>
      <div class="field"><label>Fecha de pago</label><input id="agFecha" type="date" value="${hoyCL()}"></div>
    </div>
    <div class="row c2">
      <div class="field"><label>Forma de pago</label><select id="agPago">${optsPago('transferencia')}</select></div>
      <div class="field"><label>N° documento (opcional)</label><input id="agDoc"></div>
    </div>
    <div class="field"><label>Nota (opcional)</label><input id="agNota" placeholder="${esc(g.nombre)}"></div>
    <div class="flex" style="margin-top:6px"><div class="spacer"></div>
      <button class="btn ghost" onclick="document.getElementById('modalRoot').innerHTML=''">Cancelar</button>
      <button class="btn gold" id="agOk">Guardar</button></div>`);
  m.querySelector('#agOk').onclick = async () => {
    const monto = Number(m.querySelector('#agMonto').value);
    if (!(monto > 0)) return toast('Falta el monto', 'err');
    const fecha = m.querySelector('#agFecha').value;
    // Aviso 1: la fecha es de otro mes. Un pago de septiembre anotado para octubre deja
    // septiembre «sin anotar» y lleva a anotarlo dos veces (pasó el 2026-10-18).
    if (fecha && fecha.slice(0, 7) !== GF_PERIODO && !confirm(
        `La fecha de pago (${fechaCorta(fecha)}) es de ${mesLegible(fecha.slice(0, 7))}, pero lo estás anotando para ` +
        `${mesLegible(GF_PERIODO)}.\n\nSi este pago corresponde a ${mesLegible(fecha.slice(0, 7))}, cancela y cambia ` +
        `el mes arriba. ¿Lo anoto igual para ${mesLegible(GF_PERIODO)}?`)) return;
    // Aviso 2: ya hay un pago igual de este proveedor cerca de esa fecha.
    try {
      const d0 = new Date((fecha || hoyCL()) + 'T12:00:00');
      const iso = n => new Date(d0.getTime() + n * 864e5).toISOString().slice(0, 10);
      const { compras } = await api(`/api/compras/compras?proveedor_id=${g.proveedor_id}&desde=${iso(-45)}&hasta=${iso(45)}`);
      const igual = compras.find(c => Math.abs((Number(c.total_clp) || Number(c.total) || 0) - monto) < 1
        && (c.naturaleza || 'gasto') !== 'duplicado');
      if (igual && !confirm(`Ya hay un pago de ${clp(monto)} a ${g.proveedor_nombre || 'este proveedor'} del ` +
          `${fechaCorta(igual.fecha)}${igual.periodo ? ' (anotado para ' + mesLegible(igual.periodo) + ')' : ''}.\n\n` +
          `¿Es un pago distinto? Si es el mismo, cancela.`)) return;
    } catch { /* si la revisión falla, no bloquea el registro */ }
    try {
      await api('/api/compras/gastos-fijos/registrar', { method: 'POST', body: { id: g.id, periodo: GF_PERIODO, monto,
        fecha: m.querySelector('#agFecha').value, forma_pago: m.querySelector('#agPago').value,
        nro_doc: m.querySelector('#agDoc').value, notas: m.querySelector('#agNota').value } });
      closeModal(); toast('Anotado ✓', 'ok'); cargarGastosFijos();
    } catch (e) { toast(e.message, 'err'); }
  };
}

function editarGastoFijo(o) {
  const nuevo = !o.id;
  const m = modal(`<h3>${nuevo ? 'Nuevo gasto fijo' : 'Editar gasto fijo'}</h3>
    <div class="field"><label>Nombre</label><input id="egN" value="${esc(o.nombre || '')}" placeholder="Ej: Arriendo clínica"></div>
    <div class="row c2">
      <div class="field"><label>Proveedor (con él se reconoce el pago)</label><select id="egProv"><option value="">—</option>
        ${(CACHE.proveedores || []).map(p => `<option value="${p.id}" ${String(p.id) === String(o.proveedor_id) ? 'selected' : ''}>${esc(p.nombre)}</option>`).join('')}</select></div>
      <div class="field"><label>Categoría</label><select id="egCat"><option value="">(sin categoría)</option>${optsCategorias(o.categoria_id)}</select></div>
    </div>
    <div class="row c2">
      <div class="field"><label>Se exige desde</label><input id="egDesde" type="month" value="${esc(o.desde || mesHoyCL())}"></div>
      <div class="field"><label>Monto de referencia (opcional)</label><input id="egMonto" type="number" min="0" step="1" value="${o.monto_ref || ''}"></div>
    </div>
    <div class="field"><label>Notas</label><input id="egNotas" value="${esc(o.notas || '')}"></div>
    ${nuevo ? '' : `<label style="display:flex;gap:8px;margin:4px 0 8px"><input type="checkbox" id="egActivo" ${o.activo ? 'checked' : ''}> Activo (se exige cada mes)</label>`}
    <div class="flex" style="margin-top:6px"><div class="spacer"></div>
      <button class="btn ghost" onclick="document.getElementById('modalRoot').innerHTML=''">Cancelar</button>
      <button class="btn gold" id="egOk">Guardar</button></div>`);
  m.querySelector('#egOk').onclick = async () => {
    const body = { nombre: m.querySelector('#egN').value, proveedor_id: m.querySelector('#egProv').value || null,
      categoria_id: m.querySelector('#egCat').value || null, desde: m.querySelector('#egDesde').value,
      monto_ref: Number(m.querySelector('#egMonto').value) || 0, notas: m.querySelector('#egNotas').value };
    if (!nuevo) { body.id = o.id; body.activo = m.querySelector('#egActivo').checked; }
    try {
      await api('/api/compras/gastos-fijos' + (nuevo ? '' : '/actualizar'), { method: 'POST', body });
      closeModal(); toast('Guardado ✓', 'ok'); cargarGastosFijos();
    } catch (e) { toast(e.message, 'err'); }
  };
}

/* ══════════════════ TAB: STOCK ══════════════════ */
// Productos marcados para fusionar. Es un Set global y no se limpia al filtrar: así se
// puede buscar "tornillo", marcar uno, buscar otro nombre y marcar el segundo.
let stockSel = new Set();
let stockFiltro = '';   // se conserva al refrescar tras un ajuste (si no, hay que rebuscar)
RENDER.stock = async () => {
  const s = $('#tab-stock');
  let alertas = [];
  try { alertas = (await api('/api/compras/alertas')).productos; } catch {}
  const prods = CACHE.productos;
  s.innerHTML = `
    ${alertas.length ? `<div class="card" style="border-color:var(--warn);background:var(--warn-bg)">
      <h2 style="color:var(--warn)">⚠️ ${alertas.length} producto(s) bajo el mínimo</h2>
      <div class="flex wrap" style="margin-top:8px">${alertas.map(a => `<span class="pill low">${esc(a.nombre)}: ${a.stock_actual}/${a.stock_minimo}</span>`).join('')}</div>
    </div>` : ''}
    <div class="card">
      <div class="flex" style="margin-bottom:12px"><h2>Productos y stock</h2><div class="spacer"></div>
        <input id="stBuscar" placeholder="Filtrar…" style="max-width:220px" value="${esc(stockFiltro)}">
        ${puede('admin') ? `<button class="btn ghost sm" id="stDup" title="Productos que probablemente están dos veces">🔍 Duplicados</button>` : ''}
        ${puede('registrar') ? `<button class="btn gold sm" id="stNuevo">➕ Producto</button>` : ''}</div>
      ${puede('admin') ? `<div id="stSelBar" class="hidden" style="background:var(--light-bg);border:1px solid var(--gold);border-radius:8px;padding:8px 12px;margin-bottom:10px"></div>` : ''}
      <div class="tablewrap"><table id="stTabla"></table></div>
    </div>`;
  const pintar = () => {
    stockFiltro = $('#stBuscar').value || '';
    const q = stockFiltro.toLowerCase();
    const list = prods.filter(p => p.nombre.toLowerCase().includes(q) || (p.categoria_prod || '').toLowerCase().includes(q));
    const sel = puede('admin');
    $('#stTabla').innerHTML = `<tr>${sel ? '<th title="Marca dos productos para fusionarlos"></th>' : ''}<th>Producto</th><th>Categoría</th><th class="num">Stock</th><th>Última compra</th><th class="num">Últ. precio</th><th></th></tr>` +
      (list.length ? list.map(p => {
        const uc = p.ultima_compra;
        const low = p.stock_minimo > 0 && p.stock_actual <= p.stock_minimo;
        return `<tr>${sel ? `<td><input type="checkbox" data-sel="${p.id}" ${stockSel.has(p.id) ? 'checked' : ''} style="width:auto" title="Marcar para fusionar"></td>` : ''}
          <td><b>${esc(p.nombre)}</b> <span class="muted">${esc(p.unidad)}</span></td>
          <td class="muted">${esc(p.categoria_prod || '—')}</td>
          <td class="num"><span class="pill ${low ? 'low' : 'ok'}">${p.stock_actual}</span>${p.marca ? `<div class="muted" style="font-size:11px">${esc(p.marca)}</div>` : ''}</td>
          <td class="muted">${uc ? esc(uc.fecha) + ' · ' + esc(uc.proveedor || '—') + (uc.marca ? ' · ' + esc(uc.marca) : '') : '—'}</td>
          <td class="num">${uc ? clp(uc.precio_unitario) : '—'}</td>
          <td class="right"><button class="btn ghost sm" data-ver="${p.id}">Ver</button>
            ${puede('registrar') ? `<button class="btn ghost sm" data-ajuste="${p.id}" title="Ajustar stock (agregar, quitar o fijar)">⚖️</button>`
              : (puede('escanear') ? `<button class="btn ghost sm" data-salida="${p.id}" title="Sacar del stock">➖</button>` : '')}</td></tr>`;
      }).join('') : `<tr><td colspan="${sel ? 7 : 6}" class="empty">Sin productos. Créalos al registrar una compra o con el botón «Producto».</td></tr>`);
    $$('#stTabla [data-ver]').forEach(b => b.onclick = () => verProducto(b.dataset.ver));
    $$('#stTabla [data-salida]').forEach(b => b.onclick = () => modalSalida(prods.find(p => p.id == b.dataset.salida)));
    $$('#stTabla [data-ajuste]').forEach(b => b.onclick = () => modalAjuste(prods.find(p => p.id == b.dataset.ajuste)));
    $$('#stTabla [data-sel]').forEach(c => c.onchange = () => {
      const id = Number(c.dataset.sel);
      if (c.checked && stockSel.size >= 2) { c.checked = false; return toast('Se fusionan de a dos: desmarca uno primero', 'err'); }
      c.checked ? stockSel.add(id) : stockSel.delete(id);
      pintarSel();
    });
    pintarSel();
  };
  // Barra de los marcados: aparece con 1 (pide el segundo) y con 2 ofrece fusionar.
  const pintarSel = () => {
    const bar = $('#stSelBar'); if (!bar) return;
    const marcados = [...stockSel].map(id => prods.find(p => p.id === id)).filter(Boolean);
    stockSel = new Set(marcados.map(p => p.id));      // descarta los que ya no existen
    bar.classList.toggle('hidden', !marcados.length);
    if (!marcados.length) return;
    bar.innerHTML = `<div class="flex wrap" style="gap:8px;align-items:center">
      <span>🔀 ${marcados.map(p => `<b>${esc(p.nombre)}</b> <span class="muted">(stock ${p.stock_actual})</span>`).join(' + ')}
        ${marcados.length < 2 ? '<span class="muted"> — marca el otro producto (puedes buscarlo arriba)</span>' : ''}</span>
      <div class="spacer"></div>
      <button class="btn ghost sm" id="stSelLimpiar">Quitar marcas</button>
      ${marcados.length === 2 ? '<button class="btn gold sm" id="stSelFusionar">🔀 Fusionar estos 2</button>' : ''}</div>`;
    bar.querySelector('#stSelLimpiar').onclick = () => { stockSel.clear(); pintar(); };
    const f = bar.querySelector('#stSelFusionar');
    if (f) f.onclick = () => modalFusionar(marcados[0], marcados[1]);
  };
  $('#stBuscar').oninput = pintar;
  if ($('#stDup')) $('#stDup').onclick = modalDuplicados;
  if ($('#stNuevo')) $('#stNuevo').onclick = async () => { const p = await modalNuevoProducto(''); if (p) { await recargarCaches(); RENDER.stock(); } };
  pintar();
};

async function verProducto(id) {
  try {
    const j = await api('/api/compras/productos/' + id); const p = j.producto;
    const codigos = (p.codigos || []).map(c => `<span class="pill ok" title="${c.origen}">${esc(c.codigo)}${puede('registrar')
      ? ` <a href="#" data-etq="${esc(c.codigo)}" title="Agregar etiquetas de este código a la hoja de stickers" style="text-decoration:none">🏷️</a>` : ''}</span>`).join(' ') || '<span class="muted">ninguno</span>';
    const hist = (p.historial_precios || []).slice(0, 8);
    const maxP = Math.max(1, ...hist.map(h => h.precio_unitario));
    const m = modal(`
      <div class="flex"><h3 style="margin:0">${esc(p.nombre)}</h3><div class="spacer"></div>
        ${puede('registrar') ? `<button class="btn ghost sm" id="vpEditar">✏️ Editar</button>` : ''}
        ${puede('admin') ? `<button class="btn ghost sm" id="vpFusionar" title="Es el mismo producto que otro: juntarlos en uno">🔀 Fusionar</button>
          <button class="btn danger sm" id="vpEliminar">🗑️ Eliminar</button>` : ''}</div>
      <p class="muted" style="margin:6px 0 10px">${esc(p.categoria_prod || 'sin categoría')} · ${esc(p.unidad)}${p.marca ? ' · última marca: ' + esc(p.marca) : ''} · stock <b>${p.stock_actual}</b> (mín. ${p.stock_minimo})</p>
      <div class="field"><label>Códigos asociados (barras/QR)</label><div>${codigos}</div>
        ${puede('registrar') ? `<div class="flex" style="margin-top:8px">
          <input id="vpCod" placeholder="Escanea o escribe un código" style="flex:1">
          <button class="btn ghost sm" id="vpAddCod">Asociar</button>
          <button class="btn gold sm" id="vpGenCod" title="Crea un código propio y agrega su etiqueta a la hoja de stickers">Generar código + etiqueta</button></div>` : ''}</div>
      <div class="field"><label>Historial de precios</label>
        ${hist.length ? hist.map(h => `<div class="bar"><div class="lab">${esc(h.fecha)}${h.marca ? ' · ' + esc(h.marca) : ''}${h.por_paquete ? ' · 📦 de ' + fmtN(h.por_paquete) : ''}</div>
          <div class="track"><div class="fill" style="width:${Math.round(h.precio_unitario / maxP * 100)}%"></div></div>
          <div class="val">${clp(h.precio_unitario)}</div></div>`).join('') : '<p class="muted">Sin compras registradas.</p>'}</div>
      <div class="field"><label>Movimientos recientes</label>
        <div class="tablewrap"><table>
          <tr><th>Fecha</th><th>Tipo</th><th class="num">Cant.</th><th>Motivo</th><th>Quién</th></tr>
          ${(p.movimientos || []).slice(0, 12).map(mv => `<tr>
          <td class="muted">${esc((mv.creado || '').slice(0, 16).replace('T', ' '))}</td>
          <td><span class="pill ${mv.tipo === 'salida' ? 'low' : (mv.tipo === 'ajuste' ? 'fijo' : 'ok')}">${mv.tipo}</span></td>
          <td class="num">${mv.cantidad}</td><td class="muted">${esc(mv.motivo || '')}</td>
          <td class="muted">${esc(mv.usuario_nombre || '—')}</td></tr>`).join('')
            || '<tr><td colspan="5" class="muted">Sin movimientos.</td></tr>'}</table></div></div>
      <div class="flex" style="margin-top:14px">
        ${puede('registrar') ? `<button class="btn gold sm" id="vpAjustar">⚖️ Ajustar stock</button>` : ''}
        <div class="spacer"></div>
        <button class="btn ghost sm" onclick="document.getElementById('modalRoot').innerHTML=''">Cerrar</button></div>`);
    if (puede('registrar')) m.querySelector('#vpAjustar').onclick = () => modalAjuste(p);
    if (puede('registrar')) {
      m.querySelector('#vpAddCod').onclick = async () => {
        const cod = m.querySelector('#vpCod').value.trim(); if (!cod) return;
        try { await api('/api/compras/productos/codigo', { method: 'POST', body: { producto_id: id, codigo: cod } });
          toast('Código asociado ✓', 'ok'); verProducto(id);
        } catch (e) { toast(e.message, 'err'); }
      };
      m.querySelector('#vpGenCod').onclick = async () => {
        try { const r = await api('/api/compras/productos/generar-codigo', { method: 'POST', body: { producto_id: id, imprimir: true } });
          refrescarBadgeEtq();
          toast('Código ' + r.codigo + ' creado · su etiqueta quedó en la pestaña 🏷️ Etiquetas ✓', 'ok'); verProducto(id);
        } catch (e) { toast(e.message, 'err'); }
      };
      m.querySelector('#vpEditar').onclick = () => editarProducto(p);
      m.querySelectorAll('[data-etq]').forEach(a => a.onclick = async ev => {
        ev.preventDefault();
        const n = Number(prompt('¿Cuántas etiquetas de ' + a.dataset.etq + '?', '1'));
        if (!(n >= 1 && n <= 500)) return;
        try { await encolarEtiqueta(id, a.dataset.etq, n);
          toast(n + ' etiqueta(s) agregada(s) · imprímelas en 🏷️ Etiquetas ✓', 'ok');
        } catch (e) { toast(e.message, 'err'); }
      });
    }
    if (puede('admin')) {
      m.querySelector('#vpEliminar').onclick = () => eliminarProducto(p);
      m.querySelector('#vpFusionar').onclick = () => modalFusionar(p);
    }
  } catch (e) { toast(e.message, 'err'); }
}

function editarProducto(p) {
  const m = modal(`<h3>Editar producto</h3>
    <div class="field"><label>Nombre</label><input id="epN" value="${esc(p.nombre)}"></div>
    <div class="row c2">
      <div class="field"><label>Categoría producto</label><input id="epC" value="${esc(p.categoria_prod || '')}"></div>
      <div class="field"><label>Unidad</label><select id="epU">
        ${['unidad','caja','paquete','litro','kilo','metro','par','set'].map(u => `<option ${p.unidad===u?'selected':''}>${u}</option>`).join('')}</select></div>
    </div>
    <div class="field"><label>Stock mínimo (alerta)</label><input id="epMin" type="number" step="any" min="0" value="${p.stock_minimo}"></div>
    <div class="field"><label>Notas</label><textarea id="epNotas" rows="2">${esc(p.notas || '')}</textarea></div>
    <div class="flex" style="margin-top:6px"><div class="spacer"></div>
      <button class="btn ghost" onclick="document.getElementById('modalRoot').innerHTML=''">Cancelar</button>
      <button class="btn gold" id="epOk">Guardar</button></div>`);
  m.querySelector('#epOk').onclick = async () => {
    try {
      await api('/api/compras/productos/actualizar', { method: 'POST', body: {
        id: p.id, nombre: m.querySelector('#epN').value, categoria_prod: m.querySelector('#epC').value,
        unidad: m.querySelector('#epU').value, stock_minimo: Number(m.querySelector('#epMin').value) || 0,
        notas: m.querySelector('#epNotas').value } });
      closeModal(); toast('Producto actualizado ✓', 'ok'); await recargarCaches(); verProducto(p.id);
    } catch (e) { toast(e.message, 'err'); }
  };
}

function eliminarProducto(p) {
  const m = modal(`<h3>Eliminar producto</h3>
    <p class="muted" style="margin-bottom:14px">«${esc(p.nombre)}» se eliminará por completo (códigos y movimientos asociados también). Solo se puede si nunca tuvo compras registradas — si las tiene, te ofrecemos archivarlo en su lugar (deja de aparecer en las listas, pero conserva su historial).</p>
    <div class="flex" style="margin-top:6px"><div class="spacer"></div>
      <button class="btn ghost" onclick="document.getElementById('modalRoot').innerHTML=''">Cancelar</button>
      <button class="btn ghost sm" id="epArchivar">📦 Archivar en vez de eliminar</button>
      <button class="btn danger" id="epDelOk">Eliminar definitivamente</button></div>`);
  m.querySelector('#epArchivar').onclick = async () => {
    try { await api('/api/compras/productos/actualizar', { method: 'POST', body: { id: p.id, archivado: true } });
      closeModal(); toast('Producto archivado ✓', 'ok'); await recargarCaches(); RENDER.stock();
    } catch (e) { toast(e.message, 'err'); }
  };
  m.querySelector('#epDelOk').onclick = async () => {
    try {
      await api('/api/compras/productos/eliminar', { method: 'POST', body: { id: p.id } });
      closeModal(); toast('Producto eliminado ✓', 'ok'); await recargarCaches(); RENDER.stock();
    } catch (e) { toast(e.message, 'err'); }
  };
}

/* ── Fusionar productos duplicados ──
   El catálogo nació de dos Excel y de altas a mano, así que un mismo insumo puede
   estar dos veces con el stock y el historial partidos. Fusionar junta todo en uno. */
function modalFusionar(a, b = null) {
  let otro = b;
  // <div> y no <label>: dentro de .field las <label> van en mayúsculas, y dos nombres
  // que solo difieren en mayúsculas quedarían idénticos en pantalla.
  const fila = (p, id) => `<div class="flex" style="gap:8px;align-items:flex-start;margin:6px 0;cursor:pointer" onclick="this.querySelector('input').checked=true">
      <input type="radio" name="fuQueda" value="${id}" style="width:auto;margin-top:3px">
      <span><b>${esc(p.nombre)}</b><br><span class="muted">${esc(p.unidad)} · stock ${p.stock_actual}${p.marca ? ' · ' + esc(p.marca) : ''}${p.categoria_prod ? ' · ' + esc(p.categoria_prod) : ''}</span></span></div>`;
  const m = modal(`<h3>🔀 Fusionar productos</h3>
    <p class="muted" style="margin-bottom:10px">Para cuando el mismo insumo quedó dos veces (o con nombres distintos).
      Las compras, el historial de precios, los movimientos, los códigos QR y el stock pasan al que queda,
      y el otro desaparece. El stock se <b>suma</b>.</p>
    <div class="field"><label>Producto 1</label><div id="fuA"></div></div>
    <div class="field"><label>Producto 2 — el que es igual</label><div id="fuBuscar"></div><div id="fuB"></div></div>
    <div id="fuQueda" class="hidden" style="margin-top:6px"><div class="field"><label>¿Con qué nombre queda?</label><div id="fuOpciones"></div></div></div>
    <div id="fuUnidad" class="hidden" style="background:var(--warn-bg);border:1px solid var(--warn);border-radius:8px;padding:10px;margin:8px 0">
      ⚠️ Las unidades no coinciden: el stock se sumaría tal cual (ej. 3 cajas + 40 unidades = 43).
      <label class="flex" style="gap:6px;margin-top:6px"><input type="checkbox" id="fuForzar" style="width:auto"> Entiendo, fusionar igual</label></div>
    <div class="flex" style="margin-top:12px"><div class="spacer"></div>
      <button class="btn ghost" onclick="document.getElementById('modalRoot').innerHTML=''">Cancelar</button>
      <button class="btn gold" id="fuOk" disabled>Fusionar</button></div>`);
  m.querySelector('#fuA').innerHTML = `<b>${esc(a.nombre)}</b> <span class="muted">${esc(a.unidad)} · stock ${a.stock_actual}</span>`;
  const pintar = () => {
    m.querySelector('#fuB').innerHTML = otro ? `<div style="margin-top:6px"><b>${esc(otro.nombre)}</b> <span class="muted">${esc(otro.unidad)} · stock ${otro.stock_actual}</span></div>` : '';
    m.querySelector('#fuQueda').classList.toggle('hidden', !otro);
    m.querySelector('#fuUnidad').classList.toggle('hidden', !otro || otro.unidad === a.unidad);
    m.querySelector('#fuOk').disabled = !otro;
    if (!otro) return;
    // Por defecto queda el nombre más largo (suele ser el más descriptivo); si empatan,
    // el que tiene más stock, que suele ser el que se ha estado usando.
    const largo = p => (p.nombre || '').replace(/\s+/g, ' ').trim().length;
    const quedaA = largo(a) !== largo(otro) ? largo(a) > largo(otro)
      : Number(a.stock_actual) >= Number(otro.stock_actual);
    m.querySelector('#fuOpciones').innerHTML = fila(a, a.id) + fila(otro, otro.id);
    m.querySelector(`input[name=fuQueda][value="${quedaA ? a.id : otro.id}"]`).checked = true;
  };
  if (!b) {
    const bs = buscador({ items: CACHE.productos.filter(x => x.id !== a.id), placeholder: 'Busca el otro producto…',
      onPick: it => { otro = it; pintar(); } });
    m.querySelector('#fuBuscar').appendChild(bs.wrap);
  }
  pintar();
  m.querySelector('#fuOk').onclick = async () => {
    const queda = Number(m.querySelector('input[name=fuQueda]:checked').value);
    const sale = queda === a.id ? otro.id : a.id;
    try {
      const r = await api('/api/compras/productos/fusionar', { method: 'POST', body: {
        origen_id: sale, destino_id: queda, forzar_unidad: m.querySelector('#fuForzar').checked } });
      stockSel.clear();
      closeModal(); toast('Productos fusionados ✓ · stock ' + r.stock, 'ok');
      await recargarCaches(); RENDER.stock(); verProducto(queda);
    } catch (e) { toast(e.message, 'err'); }
  };
}

async function modalDuplicados() {
  const m = modal(`<h3>🔍 Posibles duplicados</h3><div id="dupBody" class="muted">Buscando…</div>
    <div class="flex" style="margin-top:12px"><div class="spacer"></div>
      <button class="btn ghost" onclick="document.getElementById('modalRoot').innerHTML=''">Cerrar</button></div>`);
  try {
    const { pares } = await api('/api/compras/productos/duplicados');
    const b = m.querySelector('#dupBody');
    if (!pares.length) { b.innerHTML = 'No se encontraron productos repetidos. 🎉'; return; }
    b.classList.remove('muted');
    b.innerHTML = `<p class="muted" style="margin-bottom:8px"><b>Igual</b> = mismo nombre (casi seguro repetido).
        <b>Parecido</b> = revisa antes: puede ser un error de tipeo o un producto distinto.</p>
      <div class="tablewrap"><table>${pares.map((x, i) => `<tr>
        <td><span class="pill ${x.tipo === 'igual' ? 'low' : 'fijo'}">${x.tipo}</span></td>
        <td>${esc(x.a.nombre)} <span class="muted">· ${esc(x.a.unidad)} · stock ${x.a.stock_actual}</span><br>
            ${esc(x.b.nombre)} <span class="muted">· ${esc(x.b.unidad)} · stock ${x.b.stock_actual}</span></td>
        <td class="right"><button class="btn gold sm" data-par="${i}">Fusionar…</button></td></tr>`).join('')}</table></div>`;
    b.querySelectorAll('[data-par]').forEach(btn => btn.onclick = () => {
      const x = pares[Number(btn.dataset.par)]; modalFusionar(x.a, x.b);
    });
  } catch (e) { toast(e.message, 'err'); }
}

function modalSalida(prod) {
  const m = modal(`
    <h3>Sacar del stock</h3>
    <p class="muted" style="margin-bottom:12px">${esc(prod.nombre)} — stock actual <b>${prod.stock_actual}</b> ${esc(prod.unidad)}</p>
    <div class="row c2">
      <div class="field"><label>Cantidad</label><input id="msCant" type="number" value="1" step="any" min="0"></div>
      <div class="field"><label>Motivo</label><input id="msMotivo" value="Consumo"></div>
    </div>
    <div class="flex" style="margin-top:6px"><div class="spacer"></div>
      <button class="btn ghost" onclick="document.getElementById('modalRoot').innerHTML=''">Cancelar</button>
      <button class="btn gold" id="msOk">Descontar</button></div>`);
  m.querySelector('#msOk').onclick = async () => {
    try { await api('/api/compras/salida', { method: 'POST', body: { producto_id: prod.id, cantidad: Number(m.querySelector('#msCant').value) || 0, motivo: m.querySelector('#msMotivo').value } });
      closeModal(); toast('Stock descontado ✓', 'ok'); await recargarCaches(); RENDER.stock();
    } catch (e) { toast(e.message, 'err'); }
  };
}

// Ajuste manual del stock en los 3 sentidos: agregar (entrada), quitar (salida) o
// fijar la cantidad real contada (ajuste de inventario). Todo queda en el historial
// del producto con el usuario que lo hizo.
function modalAjuste(prod) {
  const actual = Number(prod.stock_actual) || 0;
  const m = modal(`
    <h3>Ajustar stock</h3>
    <p class="muted" style="margin-bottom:12px">${esc(prod.nombre)} — stock actual <b id="ajActual">${actual}</b> ${esc(prod.unidad)}</p>
    <div class="field"><label>Qué quieres hacer</label>
      <select id="ajModo">
        <option value="entrada">➕ Agregar al stock (llegó más, devolución)</option>
        <option value="salida">➖ Quitar del stock (consumo, pérdida, vencido)</option>
        <option value="ajuste">🔢 Fijar la cantidad real (inventario contado)</option>
      </select></div>
    <div class="row c2">
      <div class="field"><label id="ajLabelCant">Cantidad a agregar</label>
        <input id="ajCant" type="number" value="1" step="any" min="0"></div>
      <div class="field"><label>Motivo</label><input id="ajMotivo" placeholder="Ej: llegó pedido"></div>
    </div>
    <p class="muted" id="ajResumen" style="font-size:13px;margin-bottom:8px"></p>
    <div class="flex" style="margin-top:6px"><div class="spacer"></div>
      <button class="btn ghost" onclick="document.getElementById('modalRoot').innerHTML=''">Cancelar</button>
      <button class="btn gold" id="ajOk">Guardar ajuste</button></div>`);

  const $$m = s => m.querySelector(s);
  const MOTIVOS = { entrada: 'Ingreso manual', salida: 'Consumo', ajuste: 'Inventario físico' };
  const LABELS = { entrada: 'Cantidad a agregar', salida: 'Cantidad a quitar', ajuste: 'Cantidad real contada' };
  const refrescar = () => {
    const modo = $$m('#ajModo').value, cant = Number($$m('#ajCant').value) || 0;
    $$m('#ajLabelCant').textContent = LABELS[modo];
    $$m('#ajMotivo').placeholder = MOTIVOS[modo];
    const nuevo = modo === 'entrada' ? actual + cant : modo === 'salida' ? actual - cant : cant;
    const signo = nuevo > actual ? '▲' : nuevo < actual ? '▼' : '=';
    $$m('#ajResumen').innerHTML = `Stock quedará en <b>${nuevo}</b> ${esc(prod.unidad)} ${signo} (antes ${actual})` +
      (nuevo < 0 ? ' <span style="color:var(--danger)">— quedaría negativo</span>' : '');
  };
  $$m('#ajModo').onchange = refrescar;
  $$m('#ajCant').oninput = refrescar;
  refrescar();

  $$m('#ajOk').onclick = async () => {
    const modo = $$m('#ajModo').value, cant = Number($$m('#ajCant').value);
    if (!(cant >= 0) || (modo !== 'ajuste' && cant <= 0)) return toast('Ingresa una cantidad válida', 'err');
    try {
      const j = await api('/api/compras/movimiento', { method: 'POST', body: {
        producto_id: prod.id, tipo: modo, cantidad: cant,
        motivo: $$m('#ajMotivo').value.trim() || MOTIVOS[modo] } });
      closeModal(); toast(`Stock actualizado: ${j.stock_actual} ${prod.unidad} ✓`, 'ok');
      await recargarCaches(); RENDER.stock();
    } catch (e) { toast(e.message, 'err'); }
  };
}

/* ══════════════════ TAB: ESCANEAR SALIDA ══════════════════ */
let scanStream = null, scanLoop = null, scanDetector = null, scanBusy = false;
RENDER.escanear = () => {
  const s = $('#tab-escanear');
  const soporta = 'BarcodeDetector' in window;
  s.innerHTML = `
    <div class="card">
      <h2>Escanear salida de stock</h2>
      <div class="sub">Escanea el código de barras o QR de la caja que sacas; se descuenta del stock.</div>
      <div class="row c2">
        <div class="field"><label>Código (lector USB o manual)</label>
          <input id="scInput" placeholder="Apunta el lector aquí y escanea…" autocomplete="off"></div>
        <div class="field"><label>Cantidad a descontar</label><input id="scCant" type="number" value="1" step="any" min="0"></div>
      </div>
      <div class="flex wrap">
        ${soporta ? `<button class="btn" id="scCam">📷 Escanear con cámara</button>` : `<span class="muted">La cámara no está disponible en este navegador; usa un lector USB o escribe el código.</span>`}
      </div>
      <div id="scCamBox" class="scanbox hidden" style="margin-top:14px"><video id="video" autoplay muted playsinline></video>
        <p style="margin-top:8px;font-size:13px">Apunta al código…</p></div>
      <div id="scResult" style="margin-top:14px"></div>
    </div>`;
  const inp = $('#scInput'); inp.focus();
  // Lector USB: la mayoría envía "Enter" al final → se procesa al instante (handler abajo).
  // Auto-descuento sin Enter: se detecta un escáner por la VELOCIDAD ENTRE TECLAS —
  // un lector mete los caracteres a <35ms entre sí; una persona tipea mucho más lento.
  // Así, escribir a mano NUNCA dispara solo (exige Enter) y no hay falsos positivos.
  let lastKey = 0, maxGap = 0, scTimer = null;
  const resetGap = () => { lastKey = 0; maxGap = 0; };
  const enviar = () => { const v = inp.value.trim(); inp.value = ''; resetGap(); clearTimeout(scTimer); if (v) procesarCodigo(v); };
  inp.onkeydown = e => {
    if (e.key === 'Enter') { e.preventDefault(); enviar(); return; }
    if (e.key.length === 1) {                 // solo teclas de carácter
      const now = performance.now();
      if (lastKey) maxGap = Math.max(maxGap, now - lastKey);
      lastKey = now;
    }
  };
  inp.oninput = () => {
    clearTimeout(scTimer);
    scTimer = setTimeout(() => {
      const v = inp.value.trim();
      // ráfaga de escáner: 6+ caracteres y TODAS las teclas llegaron muy rápido
      if (v.length >= 6 && maxGap > 0 && maxGap < 35) enviar();
      resetGap();
    }, 150);
  };
  if (soporta) $('#scCam').onclick = toggleCam;
};
async function toggleCam() {
  if (scanStream) return pararCam();
  try {
    scanDetector = scanDetector || new window.BarcodeDetector({
      formats: ['qr_code', 'ean_13', 'ean_8', 'code_128', 'code_39', 'upc_a', 'upc_e', 'itf', 'codabar', 'data_matrix'] });
    scanStream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: 'environment' } });
    const v = $('#video'); v.srcObject = scanStream;
    $('#scCamBox').classList.remove('hidden'); $('#scCam').textContent = '⏹ Detener cámara';
    const tick = async () => {
      if (!scanStream) return;
      if (!scanBusy) {
        scanBusy = true;
        try { const codes = await scanDetector.detect(v); if (codes && codes.length) { pararCam(); procesarCodigo(codes[0].rawValue); return; } }
        catch {}
        scanBusy = false;
      }
      scanLoop = requestAnimationFrame(tick);
    };
    tick();
  } catch (e) { toast('No se pudo abrir la cámara: ' + e.message, 'err'); }
}
function pararCam() {
  if (scanLoop) cancelAnimationFrame(scanLoop);
  if (scanStream) { scanStream.getTracks().forEach(t => t.stop()); scanStream = null; }
  scanBusy = false;
  const box = $('#scCamBox'); if (box) box.classList.add('hidden');
  const b = $('#scCam'); if (b) b.textContent = '📷 Escanear con cámara';
}
async function procesarCodigo(codigo) {
  if (!codigo) return;
  const cant = Number($('#scCant')?.value) || 1;
  try {
    const j = await api('/api/compras/salida', { method: 'POST', body: { codigo, cantidad: cant, motivo: 'Consumo (escaneo)' } });
    beep(true);
    $('#scResult').innerHTML = `<div class="card" style="border-color:var(--ok);background:var(--ok-bg);margin:0">
      <b>${esc(j.producto.nombre)}</b> — descontado ${cant} ${esc(j.producto.unidad)}. Stock ahora: <b>${j.stock_actual}</b></div>`;
    toast('Salida registrada ✓', 'ok');
  } catch (e) {
    beep(false);
    if (/no reconocido/i.test(e.message)) ofrecerMapear(codigo);
    else toast(e.message, 'err');
  }
  $('#scInput')?.focus();
}
function ofrecerMapear(codigo) {
  if (!puede('registrar')) { toast('Código no reconocido', 'err'); return; }
  const bus = buscador({
    items: CACHE.productos, placeholder: 'Buscar producto para asociar…',
    onPick: async it => {
      try { await api('/api/compras/productos/codigo', { method: 'POST', body: { producto_id: it.id, codigo } });
        toast('Código asociado a ' + it.nombre + ' ✓', 'ok'); closeModal(); procesarCodigo(codigo);
      } catch (e) { toast(e.message, 'err'); }
    },
    onCrear: async txt => { const p = await modalNuevoProducto(txt); if (p) { await api('/api/compras/productos/codigo', { method: 'POST', body: { producto_id: p.id, codigo } }); toast('Producto creado y código asociado ✓', 'ok'); closeModal(); procesarCodigo(codigo); } return null; }
  });
  const m = modal(`<h3>Código nuevo</h3><p class="muted" style="margin-bottom:12px">El código <b>${esc(codigo)}</b> no está asociado a ningún producto. Asócialo una vez y de ahí en adelante se reconocerá solo.</p><div id="mapSlot"></div>
    <div class="flex" style="margin-top:14px"><div class="spacer"></div><button class="btn ghost" onclick="document.getElementById('modalRoot').innerHTML=''">Cancelar</button></div>`);
  m.querySelector('#mapSlot').appendChild(bus.wrap);
}
function beep(ok) {
  try { const ac = new (window.AudioContext || window.webkitAudioContext)(); const o = ac.createOscillator(); const g = ac.createGain();
    o.connect(g); g.connect(ac.destination); o.frequency.value = ok ? 880 : 220; g.gain.value = .1; o.start(); o.stop(ac.currentTime + .12);
  } catch {}
}

/* ══════════════════ TAB: PEDIR INSUMOS ══════════════════ */
// Lo que usa todo el equipo en vez del chat. El rol `pedidos` solo ve esto.
let CATALOGO = [], MIOS = [], pedirCat = '', pedirQ = '', pedirTope = 30;
const plano = s => (s || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().replace(/(\d),(?=\d)/g, '$1.');

RENDER.pedir = async () => {
  const s = $('#tab-pedir');
  s.innerHTML = `
    <div class="card">
      <h2>Pedir insumos</h2>
      <div class="sub">Busca lo que falta y toca Pedir.</div>
      <input id="piQ" type="search" placeholder="Ej: guantes M, elásticos 4,8" aria-label="Buscar insumo" value="${esc(pedirQ)}">
      <div class="chips" id="piCats" style="margin-top:10px"></div>
      <div id="piLista"><p class="muted">Cargando…</p></div>
      <div class="insumo"><div class="txt"><b>¿No está en la lista?</b><small>Escríbelo y, si puedes, agrega una foto.</small></div>
        <button class="btn ghost" id="piLibre">Escribirlo</button></div>
    </div>
    <div class="card"><h2>${QR ? 'Pedidos de ' + esc(ME.nombre) : 'Mis pedidos'}</h2><div id="piMios"><p class="muted">Cargando…</p></div></div>`;
  $('#piQ').oninput = e => { pedirQ = e.target.value; pedirTope = 30; pintarCatalogo(); };
  $('#piLibre').onclick = () => modalLibre(pedirQ);
  await Promise.all([cargarCatalogo(), cargarMios()]);
};

async function cargarCatalogo() {
  try { CATALOGO = (await api('/api/compras/pedir/catalogo')).productos; }
  catch (e) { $('#piLista').innerHTML = `<p class="empty">${esc(e.message)}</p>`; return; }
  CATALOGO.forEach(p => { p._q = plano(`${p.nombre} ${p.ultima?.marca || ''}`); });
  const n = {};
  CATALOGO.forEach(p => { if (p.categoria) n[p.categoria] = (n[p.categoria] || 0) + 1; });
  const cats = Object.keys(n).filter(c => n[c] > 1).sort((a, b) => n[b] - n[a]);
  if (!cats.includes(pedirCat)) pedirCat = '';
  $('#piCats').innerHTML = ['', ...cats].map(c =>
    `<button class="chip ${c === pedirCat ? 'on' : ''}" data-cat="${esc(c)}">${c ? esc(c) : 'Lo más comprado'}</button>`).join('');
  $$('#piCats [data-cat]').forEach(b => b.onclick = () => {
    pedirCat = b.dataset.cat; pedirTope = 30;
    $$('#piCats .chip').forEach(x => x.classList.toggle('on', x === b));
    pintarCatalogo();
  });
  pintarCatalogo();
}

// Dónde, cuándo y cuánto se compró la última vez. El precio solo llega si el rol lo ve.
function ultimaTxt(u, unidad) {
  if (!u) return 'Sin compras registradas';
  return ['Última compra: ' + fechaCorta(u.fecha), u.proveedor && esc(u.proveedor), cantU(u.cantidad, unidad),
    u.marca && esc(u.marca), u.precio && `${clp(u.precio)} c/u`].filter(Boolean).join(' · ');
}
function estadoTxt(a) {
  if (a.estado === 'pedido') return `<span class="pill ok">Viene en camino, pedido ${haceDias(a.dias)}</span>`;
  const quien = a.personas.length ? ` · ${a.personas.map(esc).join(', ')}` : '';
  return `<span class="pill variable">Ya solicitado${a.cantidad ? ': ' + fmtN(a.cantidad) : ''}${quien}</span>`;
}

function pintarCatalogo() {
  const box = $('#piLista'); if (!box) return;
  // Todas las palabras, en cualquier orden y sin tildes; el plural no estorba.
  const pal = plano(pedirQ).split(/\s+/).filter(Boolean).map(w => w.length > 4 ? w.replace(/(?<=[^aeiou])es$|s$/, '') : w);
  let l = CATALOGO.filter(p => (!pedirCat || p.categoria === pedirCat) && pal.every(w => p._q.includes(w)));
  if (!pedirCat && !pal.length) l = l.filter(p => p.veces);
  l.sort((a, b) => b.veces - a.veces || a.nombre.localeCompare(b.nombre, 'es'));
  box.innerHTML = l.slice(0, pedirTope).map(p => `<div class="insumo"><div class="txt"><b>${esc(p.nombre)}</b>
      <small>${ultimaTxt(p.ultima, p.unidad)}</small>
      ${p.stock != null ? `<small>Quedan ${cantU(p.stock, p.unidad)} según el sistema</small>` : ''}
      ${p.activo ? estadoTxt(p.activo) : ''}</div>
      ${p.activo?.estado === 'pedido' ? '' : `<button class="btn ${p.activo ? 'ghost' : 'gold'}" data-pedir="${p.id}">Pedir</button>`}</div>`).join('')
    + (l.length > pedirTope ? `<button class="btn ghost" id="piMas" style="width:100%">Ver más (${l.length - pedirTope})</button>` : '')
    || `<p class="empty">No encontré «${esc(pedirQ)}»${pedirCat ? ' en ' + esc(pedirCat) : ''}. Prueba con otra palabra o escríbelo abajo.</p>`;
  if ($('#piMas')) $('#piMas').onclick = () => { pedirTope += 60; pintarCatalogo(); };
  box.querySelectorAll('[data-pedir]').forEach(b => b.onclick = () => {
    // Si ya lo pedí (o lo pidió alguien de mi área), se abre lo pedido para corregirlo.
    const id = +b.dataset.pedir;
    modalPedir(CATALOGO.find(p => p.id === id), MIOS.find(m => m.producto_id === id && m.estado === 'pendiente'));
  });
}

const CAMPOS_PEDIR = (cant, urgente, nota) => `
    <div class="field"><label for="mpCant">Cantidad</label><input id="mpCant" type="number" inputmode="decimal" min="0" step="any" value="${cant ?? ''}">
      <div class="muted" id="mpSug" style="font-size:13px;margin-top:4px"></div></div>
    <label class="marcar"><input type="checkbox" id="mpPoco"> Queda poco, que decida la cantidad quien compra</label>
    <label class="marcar"><input type="checkbox" id="mpUrg" ${urgente ? 'checked' : ''}> Es urgente</label>
    <div class="field" style="margin-top:6px"><label for="mpNota">Nota (opcional)</label><input id="mpNota" maxlength="300" value="${esc(nota || '')}"></div>`;
function enlazarPoco(m, marcado) {
  const c = m.querySelector('#mpCant'), p = m.querySelector('#mpPoco');
  p.checked = !!marcado; c.disabled = p.checked;
  p.onchange = () => { c.disabled = p.checked; if (!p.checked) c.focus(); };
}
// La cantidad del formulario: número, null = «queda poco», undefined = falta llenarla.
function cantidadPedida(m) {
  if (m.querySelector('#mpPoco').checked) return null;
  const n = Number(m.querySelector('#mpCant').value);
  if (n > 0) return n;
  toast('Escribe la cantidad o marca «Queda poco»', 'err');
}

function modalPedir(p, mio) {
  const m = modal(`<h3>${esc(p.nombre)}</h3>
    <p class="muted" style="margin:-8px 0 12px;font-size:14px">${ultimaTxt(p.ultima, p.unidad)}</p>
    ${!mio && p.activo ? `<p style="margin-bottom:12px">${estadoTxt(p.activo)}<br><span class="muted" style="font-size:13px">Lo que pidas se suma a lo de los demás. Si ya lo pediste tú, se corrige tu cantidad.</span></p>` : ''}
    ${mio ? `<p class="muted" style="margin-bottom:12px;font-size:14px">${QR ? `Alguien de ${esc(ME.nombre)} ya lo pidió` : 'Ya lo pediste'}. Puedes corregir la cantidad.</p>` : ''}
    ${CAMPOS_PEDIR(mio?.cantidad, mio?.urgente, mio?.nota)}
    <div class="flex" style="margin-top:8px"><div class="spacer"></div><button class="btn ghost" id="mpNo">Cancelar</button><button class="btn gold" id="mpOk">${mio ? 'Guardar' : 'Pedir'}</button></div>`);
  enlazarPoco(m, mio && !mio.cantidad);
  m.querySelector('#mpNo').onclick = closeModal;
  api('/api/compras/solicitudes/sugerir?producto_id=' + p.id).then(({ sugerencia: g }) => {
    if (g.base === 'sin historial') return;
    m.querySelector('#mpSug').textContent = `Sugerido: ${fmtN(g.cantidad)} (${g.base})`;
    const c = m.querySelector('#mpCant');
    if (!c.value && !mio && g.cantidad > 0) c.value = g.cantidad;
  }).catch(() => {});
  m.querySelector('#mpOk').onclick = async e => {
    const cantidad = cantidadPedida(m); if (cantidad === undefined) return;
    e.target.disabled = true;
    try {
      const r = await api('/api/compras/pedir', { method: 'POST', body: { producto_id: p.id, cantidad,
        urgente: m.querySelector('#mpUrg').checked, nota: m.querySelector('#mpNota').value } });
      closeModal();
      toast(r.n ? 'Pedido guardado ✓' : 'Ya viene en camino: no hace falta pedirlo', r.n ? 'ok' : '');
      cargarCatalogo(); cargarMios(); refrescarPendientesBadge();
    } catch (err) { toast(err.message, 'err'); e.target.disabled = false; }
  };
}

function modalLibre(texto) {
  const m = modal(`<h3>Pedir algo que no está en la lista</h3>
    <div class="field"><label for="mlTxt">Qué necesitas</label><input id="mlTxt" maxlength="200" value="${esc(texto || '')}" placeholder="Nombre, medida, marca"></div>
    ${CAMPOS_PEDIR()}
    <div class="field"><label for="mlFoto">Foto (opcional)</label><input id="mlFoto" type="file" accept="image/*"></div>
    <div class="flex" style="margin-top:8px"><div class="spacer"></div><button class="btn ghost" id="mpNo">Cancelar</button><button class="btn gold" id="mpOk">Pedir</button></div>`);
  enlazarPoco(m);
  m.querySelector('#mpNo').onclick = closeModal;
  m.querySelector('#mpOk').onclick = async e => {
    const cantidad = cantidadPedida(m); if (cantidad === undefined) return;
    e.target.disabled = true;
    try {
      const fd = new FormData(), f = m.querySelector('#mlFoto').files[0];
      fd.append('texto', m.querySelector('#mlTxt').value);
      fd.append('cantidad', cantidad ?? '');
      fd.append('urgente', m.querySelector('#mpUrg').checked ? '1' : '');
      fd.append('nota', m.querySelector('#mpNota').value);
      if (f) fd.append('foto', await downscale(f), 'foto.jpg');
      await api('/api/compras/pedir/libre', { method: 'POST', body: fd });
      closeModal(); toast('Pedido guardado ✓', 'ok'); cargarMios(); refrescarPendientesBadge();
    } catch (err) { toast(err.message, 'err'); e.target.disabled = false; }
  };
}

const ESTADO_MIO = {
  por_revisar: ['variable', 'Por revisar'], pendiente: ['variable', 'Pendiente'], pedido: ['fijo', 'Pedido, viene en camino'],
  llego: ['ok', 'Llegó'], comprado: ['ok', 'Comprado'], cancelado: ['low', 'No se comprará'], descartado: ['low', 'No se comprará'],
};
async function cargarMios() {
  const box = $('#piMios'); if (!box) return;
  let l;
  try { l = MIOS = (await api('/api/compras/pedir/mios')).pedidos; }
  catch (e) { box.innerHTML = `<p class="empty">${esc(e.message)}</p>`; return; }
  const abierto = p => p.estado === 'pendiente' || p.estado === 'por_revisar';
  box.innerHTML = l.map(p => {
    const [clase, txt] = ESTADO_MIO[p.estado] || ['', p.estado];
    return `<div class="insumo" style="flex-wrap:wrap"><div class="txt" style="min-width:180px"><b>${esc(p.producto || p.texto)}</b>
      <small>${p.cantidad ? cantU(p.cantidad, p.unidad) : 'Queda poco'} · ${fechaCorta(p.creado)}${p.nota ? ' · ' + esc(p.nota) : ''}${p.descartado ? ' · ' + esc(p.descartado) : ''}</small>
      <span class="pill ${clase}">${txt}</span>${p.urgente && abierto(p) ? ' <span class="pill low">Urgente</span>' : ''}</div>
      ${abierto(p) ? `<div class="flex">${p.estado === 'pendiente' ? `<button class="btn ghost" data-cambiar="${p.id}">Cambiar</button>` : ''}
      <button class="btn ghost" data-retirar="${p.id}">Retirar</button></div>` : ''}</div>`;
  }).join('') || '<p class="empty">Aquí verás en qué va cada cosa que pidas.</p>';
  box.querySelectorAll('[data-cambiar]').forEach(b => b.onclick = () => {
    const mio = l.find(p => p.id === +b.dataset.cambiar);
    modalPedir(CATALOGO.find(p => p.id === mio.producto_id) || { id: mio.producto_id, nombre: mio.producto, unidad: mio.unidad }, mio);
  });
  box.querySelectorAll('[data-retirar]').forEach(b => b.onclick = async () => {
    try { await api('/api/compras/pedir/anular', { method: 'POST', body: { id: +b.dataset.retirar } }); toast('Pedido retirado', 'ok'); }
    catch (e) { toast(e.message, 'err'); }
    cargarCatalogo(); cargarMios(); refrescarPendientesBadge();
  });
}

/* ══════════════════ TAB: SOLICITUDES DE COMPRA ══════════════════ */
let solicitudItems = [];   // {producto_id, nombre, unidad, cantidad, razon}
let _sugCache = [];

RENDER.solicitudes = async () => {
  const s = $('#tab-solicitudes');
  s.innerHTML = `
    <div class="card">
      <div class="flex"><h2>🛒 Pendientes por comprar</h2><div class="spacer"></div><span id="solPendN" class="muted"></span></div>
      <div class="sub">Agrupados por proveedor (el de la última compra, o el que elijas). «Preparar pedido» deja listo el correo o el carrito. Al registrar la compra se cierran solos.</div>
      <div id="solLibres"></div>
      <div id="solPend"></div>
    </div>
    <div class="card hidden" id="solPedCard">
      <h2>🚚 Pedido, falta que llegue</h2>
      <div class="tablewrap"><table id="solPed"></table></div>
    </div>
    <div class="card">
      <h2>Agregar varios a la vez</h2>
      <div class="sub">Para armar una compra completa. Cada producto trae su última compra y una cantidad sugerida. Para pedir una sola cosa es más rápido «Pedir insumos».</div>
      <button class="btn ghost sm" id="solChat" style="margin-bottom:12px">📋 Pegar lista del chat</button>
      <div id="solAddSlot" class="field"></div>
      <div id="solItems"></div>
      <div id="solEmpty" class="empty">Aún no agregas productos a la solicitud.</div>
      <div class="field" style="margin-top:10px"><label>Nota (opcional)</label><input id="solNota" placeholder="Ej: para el próximo mes"></div>
      <div class="flex"><div class="spacer"></div><button class="btn gold" id="solEnviar">📨 Enviar solicitud</button></div>
    </div>
    <div class="card">
      <h2>💡 Sugerencias del sistema</h2>
      <div class="sub">Productos que conviene comprar por stock bajo el mínimo o por proyección de consumo (días de stock restantes).</div>
      <div id="solSug"><p class="muted">Calculando…</p></div>
    </div>
    <details class="card hidden" id="solCompCard">
      <summary><b>Comprado en los últimos 30 días</b></summary>
      <div class="tablewrap" style="margin-top:10px"><table id="solComp"></table></div>
    </details>`;
  $('#solChat').onclick = modalPegarChat;
  const bus = buscador({
    items: CACHE.productos, placeholder: 'Buscar producto para solicitar…',
    onPick: async it => { await agregarSolicitudItem(it); bus.reset(); },
    onCrear: puede('registrar') ? async txt => { const p = await modalNuevoProducto(txt); if (p) { await agregarSolicitudItem(p); bus.reset(); } return null; } : null
  });
  $('#solAddSlot').appendChild(bus.wrap);
  $('#solEnviar').onclick = enviarSolicitud;
  pintarSolicitudItems();
  cargarSugerencias();
  cargarPendientes();
};

async function agregarSolicitudItem(prod) {
  if (solicitudItems.find(i => i.producto_id === prod.id)) return;
  let cantidad = 1, razon = '';
  try {
    const r = await api('/api/compras/solicitudes/sugerir?producto_id=' + prod.id);
    cantidad = r.sugerencia.cantidad; razon = r.sugerencia.base;
  } catch {}
  solicitudItems.push({ producto_id: prod.id, nombre: prod.nombre, unidad: prod.unidad || 'unidad', cantidad, razon });
  pintarSolicitudItems();
}
function ultimaDe(pid) {
  const u = CACHE.productos.find(p => p.id === pid)?.ultima_compra;
  return u ? `<div class="muted" style="font-size:12px">Última compra: ${[fechaCorta(u.fecha), u.proveedor, fmtN(u.cantidad)].filter(Boolean).map(esc).join(' · ')}</div>` : '';
}
function pintarSolicitudItems() {
  const box = $('#solItems'); if (!box) return;
  $('#solEmpty').classList.toggle('hidden', solicitudItems.length > 0);
  box.innerHTML = solicitudItems.map((it, i) => `
    <div class="item-row" style="grid-template-columns:1fr 100px 34px">
      <div>${esc(it.nombre)} <span class="muted" style="font-size:12px">(${esc(it.unidad)})</span>${it.razon ? `<div class="muted" style="font-size:12px">Sugerido: ${esc(it.razon)}</div>` : ''}${ultimaDe(it.producto_id)}</div>
      <input type="number" min="0" step="any" value="${it.cantidad}" data-i="${i}">
      <div class="item-x" data-del="${i}">✕</div>
    </div>`).join('');
  box.querySelectorAll('input').forEach(inp => inp.oninput = () => { solicitudItems[inp.dataset.i].cantidad = Number(inp.value) || 0; });
  box.querySelectorAll('[data-del]').forEach(x => x.onclick = () => { solicitudItems.splice(+x.dataset.del, 1); pintarSolicitudItems(); });
}
async function cargarSugerencias() {
  const box = $('#solSug'); if (!box) return;
  try {
    _sugCache = (await api('/api/compras/solicitudes/sugerencias')).sugerencias;
    box.innerHTML = _sugCache.length ? `<div class="tablewrap"><table>
      <tr><th>Producto</th><th class="num">Stock</th><th>Motivo</th><th class="num">Sugerido</th><th></th></tr>
      ${_sugCache.map((sug, i) => `<tr>
        <td><b>${esc(sug.nombre)}</b> <span class="muted">${esc(sug.unidad)}</span></td>
        <td class="num"><span class="pill low">${sug.stock_actual}</span></td>
        <td class="muted">${esc(sug.razon)}${sug.rate_mensual ? ` · ~${sug.rate_mensual}/mes` : ''}</td>
        <td class="num"><b>${sug.cantidad_sugerida}</b></td>
        <td class="right"><button class="btn ghost sm" data-add="${i}">＋ Agregar</button></td></tr>`).join('')}
      </table></div>` : '<p class="muted">Nada urgente por ahora. 👍</p>';
    box.querySelectorAll('[data-add]').forEach(b => b.onclick = () => {
      const sug = _sugCache[+b.dataset.add];
      if (!solicitudItems.find(i => i.producto_id === sug.producto_id)) {
        solicitudItems.push({ producto_id: sug.producto_id, nombre: sug.nombre, unidad: sug.unidad, cantidad: sug.cantidad_sugerida, razon: sug.razon });
        pintarSolicitudItems(); toast('Agregado a la solicitud', 'ok');
      }
    });
  } catch (e) { box.innerHTML = '<p class="muted">' + esc(e.message) + '</p>'; }
}
let TABLERO = null;
const cantU = (n, u) => `${fmtN(n)} ${esc(Number(n) === 1 ? (u || 'unidad') : enUnidades(u || 'unidad'))}`;
const haceDias = n => n <= 0 ? 'hoy' : n === 1 ? 'ayer' : `hace ${n} días`;

async function cargarPendientes() {
  const box = $('#solPend'); if (!box) return;
  let t;
  try { t = TABLERO = await api('/api/compras/pedidos'); }
  catch (e) { box.innerHTML = `<p class="empty">${esc(e.message)}</p>`; return; }
  actualizarBadge(t.n_pendientes);
  $('#solPendN').textContent = t.n_pendientes ? `${t.n_pendientes} por comprar` : '';
  const edita = puede('registrar');
  const provs = CACHE.proveedores.filter(p => !p.confidencial);
  // Quién pidió qué: una línea por persona, con su cantidad y su nota.
  const persona = x => `${esc(x.nombre || 'Sin nombre')}: ${x.cantidad ? fmtN(x.cantidad) : 'queda poco'}${x.texto ? ` («${esc(x.texto)}»)` : ''}${x.nota ? `, ${esc(x.nota)}` : ''}${x.foto ? ` <a href="#" data-foto="${x.id}">ver foto</a>` : ''}`;
  const nota = p => [p.nota && !p.personas.some(x => x.nota === p.nota) && esc(p.nota),
    p.personas.length ? p.personas.map(persona).join(' · ') : esc(p.solicitante || 'Sin nombre'), haceDias(p.dias)].filter(Boolean).join(' · ');
  const urg = p => p.urgente ? '<span class="pill low">Urgente</span> ' : '';
  $('#solLibres').innerHTML = t.libres.length ? `<div style="border:1px solid var(--gold);border-radius:10px;padding:12px 14px;margin-bottom:12px">
      <b style="color:var(--navy);font-size:15px">No están en el catálogo</b>
      ${t.libres.map(l => `<div class="flex wrap" style="border-top:1px solid var(--line);padding:9px 0;margin-top:6px">
        <div style="flex:1 1 220px">${urg(l)}${esc(l.texto)}<div class="muted" style="font-size:12px">${persona({ ...l, nombre: l.solicitante, texto: '' })} · ${haceDias(l.dias)}</div></div>
        ${edita ? `<button class="btn gold sm" data-asociar="${l.id}">Elegir producto</button> <button class="btn ghost sm" data-descartar="${l.id}">No comprar</button>` : ''}</div>`).join('')}</div>` : '';
  box.innerHTML = t.grupos.length ? t.grupos.map((g, gi) => `
    <div style="border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin-bottom:12px">
      <div class="flex wrap" style="margin-bottom:6px"><b style="color:var(--navy);font-size:15px">${g.proveedor_id ? esc(g.proveedor) : 'Falta elegir proveedor'}</b>
        <span class="muted" style="font-size:13px">${g.total_ref ? `aprox. ${clp(g.total_ref)}${g.sin_precio ? `, sin contar ${g.sin_precio} sin precio anterior` : ''}` : ''}</span>
        <div class="spacer"></div>
        ${g.proveedor_id && edita ? `<button class="btn gold sm" data-pedir="${gi}">Preparar pedido</button>` : ''}</div>
      <div>
        ${g.items.map(p => `<div class="flex wrap" style="border-top:1px solid var(--line);padding:9px 0">
          <div style="flex:1 1 220px">${urg(p)}${esc(p.producto_nombre)}${p.sin_cantidad ? ` <button class="btn ghost sm" data-conf="${p.id}" data-c="${p.cantidad_sugerida}">Confirmar cantidad</button>` : ''}<div class="muted" style="font-size:12px">${nota(p)}</div></div>
          <div style="flex:0 0 84px">${edita ? `<input type="number" min="0" step="any" value="${p.cantidad_sugerida}" data-cant="${p.id}" aria-label="Cantidad" style="padding:6px 8px;text-align:right">` : cantU(p.cantidad_sugerida, p.unidad)}</div>
          <div style="flex:1 1 150px;max-width:260px">${edita ? `<select data-prov="${p.id}" aria-label="Proveedor" style="padding:6px 8px">
            <option value="">Elegir proveedor</option>${provs.map(v => `<option value="${v.id}" ${v.id === p.proveedor_id ? 'selected' : ''}>${esc(v.nombre)}</option>`).join('')}</select>` : ''}</div>
          <div style="white-space:nowrap;margin-left:auto">${edita && p.proveedor_id ? `<button class="btn ghost sm" data-enl="${p.id}" title="Dónde se compra: enlace y código">${p.url ? '🔗 Enlace' : '＋ Enlace'}</button> ` : ''}${edita ? `<button class="btn ghost sm" data-cancel="${p.id}">Quitar</button>` : ''}</div></div>`).join('')}
      </div>
    </div>`).join('') : '<p class="empty">No hay productos pendientes por comprar.</p>';

  $('#solPedCard').classList.toggle('hidden', !t.pedidos.length);
  $('#solPed').innerHTML = t.pedidos.map(p => `<tr>
    <td>${esc(p.producto_nombre)}<div class="muted" style="font-size:12px">${cantU(p.cantidad_sugerida, p.unidad)}${p.proveedor ? ' · ' + esc(p.proveedor) : ''}</div></td>
    <td><span class="pill ${p.atrasado ? 'low' : 'variable'}">Pedido ${haceDias(p.dias)}</span></td>
    <td class="right">${edita ? `<button class="btn gold sm" data-llego="${p.id}">Llegó</button>
      <button class="btn ghost sm" data-volver="${p.id}">Volver a pendiente</button>` : ''}</td></tr>`).join('');
  $('#solCompCard').classList.toggle('hidden', !t.comprados.length);
  $('#solComp').innerHTML = t.comprados.map(p => `<tr>
    <td>${esc(p.producto_nombre)}<div class="muted" style="font-size:12px">${cantU(p.cantidad_sugerida, p.unidad)}${p.compra_id ? ` · compra #${p.compra_id}` : ' · sin compra registrada'}</div></td>
    <td class="muted">${fechaCorta(p.resuelto)}</td>
    <td class="right">${edita ? `<button class="btn ghost sm" data-volver="${p.id}">Volver a pendiente</button>` : ''}</td></tr>`).join('');

  const accion = async (ruta, body, ok) => {
    try { await api('/api/compras/' + ruta, { method: 'POST', body }); if (ok) toast(ok, 'ok'); }
    catch (e) { toast(e.message, 'err'); }
    await cargarPendientes();
  };
  const s = $('#tab-solicitudes');
  const cada = (sel, fn) => s.querySelectorAll(sel).forEach(fn);
  const todos = [...t.grupos.flatMap(g => g.items), ...t.pedidos];
  cada('[data-conf]', b => b.onclick = () => accion('pedidos/editar', { id: +b.dataset.conf, cantidad: +b.dataset.c }, 'Cantidad confirmada ✓'));
  cada('[data-cancel]', b => b.onclick = () => accion('solicitudes/cancelar', { id: +b.dataset.cancel }, 'Quitado de pendientes'));
  cada('[data-cant]', i => i.onchange = () => accion('pedidos/editar', { id: +i.dataset.cant, cantidad: i.value }));
  cada('[data-prov]', i => i.onchange = () => accion('pedidos/editar', { id: +i.dataset.prov, proveedor_id: i.value || null }));
  cada('[data-volver]', b => b.onclick = () => accion('pedidos/pendiente', { id: +b.dataset.volver }, 'Volvió a pendientes'));
  cada('[data-enl]', b => b.onclick = () => modalEnlace(todos.find(p => p.id === +b.dataset.enl)));
  cada('[data-llego]', b => b.onclick = () => modalLlego(todos.find(p => p.id === +b.dataset.llego)));
  cada('[data-foto]', a => a.onclick = e => { e.preventDefault(); verFotoPedido(a.dataset.foto); });
  cada('[data-asociar]', b => b.onclick = () => modalAsociar(t.libres.find(l => l.id === +b.dataset.asociar)));
  cada('[data-descartar]', b => b.onclick = () => {
    const motivo = prompt('¿Por qué no se comprará? Lo verá quien lo pidió.');
    if (motivo && motivo.trim()) accion('pedidos/descartar', { id: +b.dataset.descartar, motivo }, 'Listo, verá el motivo en sus pedidos');
  });
  cada('[data-pedir]', b => b.onclick = () => modalPedido(t.grupos[+b.dataset.pedir]));
}

// La foto pide la sesión en un encabezado: un enlace directo no la podría abrir.
async function verFotoPedido(id) {
  try {
    const url = URL.createObjectURL(await (await api('/api/compras/pedir/foto/' + id)).blob());
    modal(`<img src="${url}" alt="Foto del pedido" style="width:100%;border-radius:8px">
      <div class="flex" style="margin-top:12px"><div class="spacer"></div><button class="btn ghost" onclick="closeModal()">Cerrar</button></div>`);
  } catch (e) { toast(e.message, 'err'); }
}

function modalAsociar(l) {
  const m = modal(`<h3>¿Qué producto es?</h3>
    <p style="margin-bottom:12px">${esc(l.solicitante || 'Alguien')} pidió <b>${esc(l.texto)}</b>. Elígelo del catálogo o créalo: la próxima vez ya aparecerá en la lista.</p>
    <div id="maSlot" style="min-height:300px"></div>
    <div class="flex"><div class="spacer"></div><button class="btn ghost" id="maNo">Cancelar</button></div>`);
  const usar = async p => {
    try { await api('/api/compras/pedidos/asociar', { method: 'POST', body: { id: l.id, producto_id: p.id } });
      closeModal(); toast('Agregado a los pendientes ✓', 'ok'); } catch (e) { toast(e.message, 'err'); }
    cargarPendientes();
  };
  const bus = buscador({ items: CACHE.productos, placeholder: 'Buscar o crear…', onPick: usar,
    onCrear: async nombre => {
      try { const j = await api('/api/compras/productos', { method: 'POST', body: { nombre, unidad: 'unidad' } });
        const p = { id: j.id, nombre, unidad: 'unidad', stock_actual: 0 }; CACHE.productos.push(p); return p;
      } catch (e) { toast(e.message, 'err'); return null; }
    } });
  m.querySelector('#maSlot').appendChild(bus.wrap);
  m.querySelector('#maNo').onclick = closeModal;
  bus.input.focus();
}

function modalEnlace(p) {
  const m = modal(`<h3>Dónde se compra</h3>
    <p style="margin-bottom:12px"><b>${esc(p.producto_nombre)}</b> en <b>${esc(p.proveedor)}</b>. Queda guardado para los próximos pedidos.</p>
    <div class="field"><label>Enlace del producto</label><input id="enUrl" type="url" value="${esc(p.url)}" placeholder="https://…"></div>
    <div class="field"><label>Código del proveedor (opcional)</label><input id="enCod" value="${esc(p.codigo)}"></div>
    <details style="font-size:13px;margin-bottom:12px"><summary style="cursor:pointer">Cómo hacer que llene el carrito solo</summary>
      <p class="muted" style="margin-top:6px">Depende de la tienda. Si al elegir el producto la dirección trae <b>?variant=</b>, pega esa.
      Si el botón de agregar tiene un enlace con <b>?add-to-cart=</b>, cópialo con clic derecho. En las demás tiendas el enlace abre la página del producto.</p></details>
    <div class="flex"><div class="spacer"></div><button class="btn ghost" id="enNo">Cancelar</button><button class="btn gold" id="enOk">Guardar</button></div>`);
  m.querySelector('#enNo').onclick = closeModal;
  m.querySelector('#enOk').onclick = async () => {
    try {
      // El proveedor puede venir de la última compra: se fija junto con el enlace.
      await api('/api/compras/pedidos/editar', { method: 'POST', body: { id: p.id, proveedor_id: p.proveedor_id,
        url: m.querySelector('#enUrl').value, codigo: m.querySelector('#enCod').value } });
      closeModal(); toast('Enlace guardado ✓', 'ok'); cargarPendientes();
    } catch (e) { toast(e.message, 'err'); }
  };
}

function modalLlego(p) {
  const m = modal(`<h3>Llegó: ${esc(p.producto_nombre)}</h3>
    <p style="margin-bottom:14px">Registra la compra para que sume al stock y al gasto. Si la factura trae varios productos, agrégalos todos ahí y se cierran juntos.</p>
    <div class="flex wrap"><button class="btn gold" id="llReg">Registrar la compra</button>
      <button class="btn ghost" id="llSolo">Solo cerrar, sin sumar stock</button></div>`);
  m.querySelector('#llReg').onclick = () => {
    closeModal();
    PRECARGA = { proveedor_id: p.proveedor_id, items: TABLERO.pedidos.filter(x => x.proveedor_id === p.proveedor_id && (p.proveedor_id || x.id === p.id)) };
    irTab('compras');
  };
  m.querySelector('#llSolo').onclick = async () => {
    try { await api('/api/compras/pedidos/llegado', { method: 'POST', body: { id: p.id } }); toast('Cerrado', 'ok'); }
    catch (e) { toast(e.message, 'err'); }
    closeModal(); cargarPendientes();
  };
}

// El pedido a un proveedor, listo: la persona lo revisa, lo manda y paga.
function modalPedido(g) {
  const prov = CACHE.proveedores.find(p => p.id === g.proveedor_id) || {};
  const c = g.carrito, hayCarrito = c.completos.length || c.enlaces.length || g.web;
  const m = modal(`<h3>Pedido a ${esc(g.proveedor)}</h3>
    ${hayCarrito ? `<div style="background:var(--light-bg);border-radius:10px;padding:12px;margin-bottom:14px">
      <b>Comprar en la tienda</b>
      ${c.completos.map(x => `<p style="margin-top:8px"><a class="btn gold sm" target="_blank" rel="noopener" href="${esc(x.url)}">Abrir carrito con ${x.productos.length} producto(s)</a></p>`).join('')}
      ${c.enlaces.map(x => `<p style="margin-top:8px"><a class="btn ghost sm" target="_blank" rel="noopener" href="${esc(x.url)}">${x.agrega ? 'Agregar al carrito' : 'Ver producto'}</a>
        <span style="font-size:13px">${fmtN(x.cantidad)} × ${esc(x.producto)}</span></p>`).join('')}
      ${c.sin_enlace.length ? `<p class="muted" style="font-size:13px;margin-top:8px">Sin enlace guardado: ${c.sin_enlace.map(esc).join(', ')}.${g.web ? ` <a target="_blank" rel="noopener" href="${esc(g.web)}">Ir a la tienda</a>` : ''}</p>` : ''}
    </div>` : ''}
    <b>${hayCarrito ? 'O pedirlo por mensaje' : 'Pedir por mensaje'}</b>
    <div class="row c2" style="margin-top:8px"><div class="field"><label>Correo del proveedor</label><input id="peMail" type="email" value="${esc(g.email)}" placeholder="ventas@proveedor.cl"></div>
      <div class="field"><label>WhatsApp</label><input id="peWa" value="${esc(g.whatsapp)}" placeholder="+56 9 …"></div></div>
    <div class="field"><label>Asunto</label><input id="peAsu" value="${esc(g.asunto)}"></div>
    <div class="field"><label>Mensaje</label><textarea id="peTxt" rows="13" style="font-size:14px">${esc(g.cuerpo)}</textarea></div>
    <div class="flex wrap" style="margin-bottom:14px">
      <button class="btn sm" id="peGmail">Abrir correo listo</button>
      <button class="btn ghost sm" id="peWaBtn">Abrir WhatsApp</button>
      <button class="btn ghost sm" id="peCopiar">Copiar mensaje</button></div>
    <div class="flex wrap" style="border-top:1px solid var(--line);padding-top:14px"><span class="muted" style="flex:1;min-width:180px;font-size:13px">Cuando ya lo hayas enviado o pagado, márcalo para que no se pida dos veces.</span>
      <button class="btn gold" id="peHecho">Ya lo pedí</button></div>`);
  const v = id => m.querySelector(id).value.trim();
  const guardar = async () => {        // el contacto queda para el próximo pedido
    const body = { id: g.proveedor_id };
    if (v('#peMail') !== g.email) body.email_pedido = v('#peMail');
    if (v('#peWa') !== g.whatsapp) body.whatsapp_pedido = v('#peWa');
    if (Object.keys(body).length === 1) return true;
    try { await api('/api/compras/proveedores/actualizar', { method: 'POST', body });
      if ('email_pedido' in body) g.email = prov.email_pedido = body.email_pedido;
      if ('whatsapp_pedido' in body) g.whatsapp = prov.whatsapp_pedido = body.whatsapp_pedido;
      return true;
    } catch (e) { toast(e.message, 'err'); return false; }
  };
  // La pestaña se abre ANTES de guardar: después de un await el navegador la bloquea.
  const abrir = async (falta, url) => {
    if (falta) return toast(falta, 'err');
    const w = window.open('', '_blank');
    if (!await guardar()) { if (w) w.close(); return; }
    if (w) { w.opener = null; w.location.href = url(); } else location.href = url();
  };
  const enc = encodeURIComponent;
  m.querySelector('#peGmail').onclick = () => abrir(v('#peMail') ? '' : 'Escribe el correo del proveedor',
    () => `https://mail.google.com/mail/?view=cm&fs=1&to=${enc(v('#peMail'))}&su=${enc(v('#peAsu'))}&body=${enc(v('#peTxt'))}`);
  m.querySelector('#peWaBtn').onclick = () => abrir(v('#peWa') ? '' : 'Escribe el WhatsApp del proveedor', () => {
    let d = v('#peWa').replace(/\D/g, ''); if (d.length === 9 && d[0] === '9') d = '56' + d;
    return `https://wa.me/${d}?text=${enc(v('#peTxt'))}`; });
  m.querySelector('#peCopiar').onclick = async () => {
    try { await navigator.clipboard.writeText(v('#peTxt')); toast('Mensaje copiado', 'ok'); }
    catch { m.querySelector('#peTxt').select(); toast('Cópialo con Ctrl+C'); }
  };
  m.querySelector('#peHecho').onclick = async () => {
    if (!await guardar()) return;
    try { const r = await api('/api/compras/pedidos/marcar', { method: 'POST', body: { ids: g.items.map(i => i.id) } });
      closeModal(); toast(`${r.n} producto(s) marcados como pedidos ✓`, 'ok');
    } catch (e) { toast(e.message, 'err'); }
    cargarPendientes();
  };
}

// Pegar la lista del chat «Insumos»: propone el producto de cada línea y la persona confirma.
function modalPegarChat() {
  const m = modal(`<h3>Pegar lista del chat</h3>
    <p class="muted" style="margin-bottom:10px">Copia los mensajes del chat Insumos y pégalos acá. Después revisas a qué producto corresponde cada línea.</p>
    <div class="field"><textarea id="pcTxt" rows="9" placeholder="Comprar elásticos 4,8 heavy&#10;Mini tornillos 1.6x12 (35)"></textarea></div>
    <div class="flex"><div class="spacer"></div><button class="btn ghost" id="pcNo">Cancelar</button><button class="btn gold" id="pcOk">Revisar lista</button></div>`);
  m.querySelector('#pcNo').onclick = closeModal;
  m.querySelector('#pcOk').onclick = async () => {
    try {
      const { lineas } = await api('/api/compras/solicitudes/interpretar', { method: 'POST', body: { texto: m.querySelector('#pcTxt').value } });
      if (!lineas.length) return toast('No encontré productos en ese texto', 'err');
      revisarChat(lineas);
    } catch (e) { toast(e.message, 'err'); }
  };
}
function revisarChat(lineas) {
  const m = modal(`<h3>Revisar lista</h3><p class="muted" style="margin-bottom:12px">Confirma a qué producto corresponde cada línea, o elige «No agregar» si ya no hace falta.</p>
    <div id="rcFilas"></div>
    <div class="flex"><div class="spacer"></div><button class="btn ghost" id="rcNo">Cancelar</button><button class="btn gold" id="rcOk">Agregar a la solicitud</button></div>`);
  const EST = { pendiente: ' (ya está pendiente)', pedido: ' (ya está pedido)' };
  const pintar = () => {
    m.querySelector('#rcFilas').innerHTML = lineas.map((l, i) => `
      <div style="border-bottom:1px solid var(--line);padding:10px 0">
        <div style="font-size:14px;margin-bottom:6px">${esc(l.texto)}${l.aviso ? ` <span class="pill low">${esc(l.aviso)}</span>` : ''}</div>
        <div style="display:grid;grid-template-columns:1fr 84px;gap:8px">
          <select data-p="${i}" aria-label="Producto"><option value="">${l.candidatos.length ? 'Elegir producto…' : 'No está en el catálogo: elegir…'}</option>
            ${l.candidatos.map(c => `<option value="${c.id}" ${c.id === l.producto_id ? 'selected' : ''}>${esc(c.nombre)}${EST[c.estado] || ''}</option>`).join('')}
            <option value="no" ${l.omitir ? 'selected' : ''}>No agregar</option><option value="buscar">Buscar otro…</option>${puede('registrar') ? '<option value="crear">Crear producto nuevo…</option>' : ''}</select>
          <input type="number" min="0" step="any" data-c="${i}" value="${l.cantidad ?? ''}" placeholder="Cant." aria-label="Cantidad"></div>
        <div data-b="${i}"></div></div>`).join('');
    m.querySelectorAll('[data-c]').forEach(x => x.oninput = () => { lineas[x.dataset.c].cantidad = x.value === '' ? null : Number(x.value); });
    m.querySelectorAll('[data-p]').forEach(x => x.onchange = async () => {
      const l = lineas[x.dataset.p];
      const usar = p => { if (!l.candidatos.find(c => c.id === p.id)) l.candidatos.push({ id: p.id, nombre: p.nombre }); l.producto_id = p.id; l.omitir = false; pintar(); };
      if (x.value === 'buscar') {
        const b = buscador({ items: CACHE.productos, placeholder: 'Buscar en el catálogo…', onPick: usar });
        const s = m.querySelector(`[data-b="${x.dataset.p}"]`); s.innerHTML = ''; s.style.marginTop = '8px'; s.appendChild(b.wrap); b.input.focus();
      } else if (x.value === 'crear') {
        // Sin abrir otro modal: esta lista a medio revisar se perdería.
        const nombre = prompt('Nombre del producto nuevo', l.buscado);
        if (!nombre || !nombre.trim()) return pintar();
        try { const j = await api('/api/compras/productos', { method: 'POST', body: { nombre: nombre.trim(), unidad: 'unidad' } });
          const p = { id: j.id, nombre: nombre.trim(), unidad: 'unidad', stock_actual: 0 }; CACHE.productos.push(p); usar(p);
        } catch (e) { toast(e.message, 'err'); pintar(); }
      } else { l.omitir = x.value === 'no'; l.producto_id = +x.value || null; }
    });
  };
  pintar();
  m.querySelector('#rcNo').onclick = closeModal;
  m.querySelector('#rcOk').onclick = async () => {
    const faltan = lineas.filter(l => !l.producto_id && !l.omitir).length;
    if (faltan) return toast(`Falta decidir ${faltan} línea(s)`, 'err');
    const van = lineas.filter(l => l.producto_id);
    if (!van.length) return toast('Elige al menos un producto', 'err');
    m.querySelector('#rcOk').disabled = true;
    for (const l of van) {
      const p = CACHE.productos.find(x => x.id === l.producto_id) || l.candidatos.find(x => x.id === l.producto_id);
      await agregarSolicitudItem(p);
      const it = solicitudItems.find(x => x.producto_id === l.producto_id);
      if (it && l.cantidad > 0) { it.cantidad = l.cantidad; it.razon = ''; }
    }
    pintarSolicitudItems(); closeModal();
    if (!$('#solNota').value) $('#solNota').value = 'Del chat Insumos';
    toast(`${van.length} línea(s) agregadas: revisa las cantidades y envía la solicitud`, 'ok');
  };
}

async function enviarSolicitud() {
  if (!solicitudItems.length) return toast('Agrega al menos un producto', 'err');
  const items = solicitudItems.map(i => ({ producto_id: i.producto_id, cantidad: i.cantidad, motivo: 'manual' }));
  try {
    const r = await api('/api/compras/solicitudes', { method: 'POST', body: { items, nota: $('#solNota').value } });
    if (r.n) toast('Solicitud enviada · se avisó a los administradores ✓', 'ok');
    if (r.ya_pedidos.length) toast(`Ya estaba pedido, no se repitió: ${r.ya_pedidos.map(p => p.producto).join(', ')}`);
    solicitudItems = []; $('#solNota').value = ''; pintarSolicitudItems(); cargarPendientes(); cargarSugerencias();
  } catch (e) { toast(e.message, 'err'); }
}

/* ══════════════════ TAB: CARGOS RECURRENTES ══════════════════ */
RENDER.recurrentes = async () => {
  const s = $('#tab-recurrentes');
  if (!puede('registrar')) { s.innerHTML = soloLectura(); return; }
  s.innerHTML = `
    <div class="card">
      <h2>🔁 Cargos recurrentes</h2>
      <div class="sub">Se generan solos cada mes en el día que elegiste, hasta que los cortes. Para crear uno nuevo, ve a «Nueva compra», elige tipo de gasto «Recurrente» y deja los productos vacíos.</div>
      <div class="tablewrap"><table id="recTabla"></table></div>
    </div>`;
  await pintarRecurrentes();
};
async function pintarRecurrentes() {
  const tbl = $('#recTabla'); if (!tbl) return;
  try {
    const list = (await api('/api/compras/suscripciones')).suscripciones;
    tbl.innerHTML = `<tr><th>Cargo</th><th>Proveedor</th><th class="num">Monto</th><th class="num">Día</th><th>Próximo cobro</th><th>Estado</th><th></th></tr>` +
      (list.length ? list.map(r => `<tr>
        <td><b>${esc(r.nombre)}</b>${r.notas ? `<div class="muted" style="font-size:11px">${esc(r.notas)}</div>` : ''}</td>
        <td class="muted">${esc(r.proveedor_nombre || '—')}</td>
        <td class="num">${money(r.monto, r.moneda)}</td>
        <td class="num">${r.dia_mes}</td>
        <td class="muted">${r.activa ? esc(r.proxima_cobranza || '—') : '—'}</td>
        <td>${r.activa ? '<span class="pill ok">activo</span>' : '<span class="pill low">cortado</span>'}
          ${r.fecha_fin ? `<div class="muted" style="font-size:11px">${r.activa ? 'hasta' : 'cortado'} ${esc(r.fecha_fin)}</div>` : (r.activa ? '<div class="muted" style="font-size:11px">indefinido</div>' : '')}</td>
        <td class="right">${r.activa ? `
          <button class="btn ghost sm" data-editar="${r.id}">Editar</button>
          <button class="btn danger sm" data-cortar="${r.id}">Cortar</button>` : ''}</td></tr>`).join('')
        : `<tr><td colspan="7" class="empty">No hay cargos recurrentes. Créalos desde «Nueva compra» → tipo de gasto «Recurrente».</td></tr>`);
    tbl.querySelectorAll('[data-cortar]').forEach(b => b.onclick = () => cortarRecurrente(list.find(r => r.id == b.dataset.cortar)));
    tbl.querySelectorAll('[data-editar]').forEach(b => b.onclick = () => editarRecurrente(list.find(r => r.id == b.dataset.editar)));
  } catch (e) { tbl.innerHTML = `<tr><td class="empty">${esc(e.message)}</td></tr>`; }
}
function cortarRecurrente(r) {
  const m = modal(`<h3>Cortar cargo recurrente</h3>
    <p class="muted" style="margin-bottom:14px">«${esc(r.nombre)}» (${money(r.monto, r.moneda)}/mes) dejará de cobrarse. Las compras ya generadas quedan en el historial.</p>
    <div class="field"><label>Último mes que se cobra</label>
      <select id="ctModo"><option value="hoy">Desde ahora (no se cobra más)</option><option value="fecha">Elegir fecha de término</option></select></div>
    <div class="field hidden" id="ctFechaWrap"><label>Fecha de término</label><input id="ctFecha" type="date" value="${new Date().toISOString().slice(0, 10)}"></div>
    <div class="flex" style="margin-top:6px"><div class="spacer"></div>
      <button class="btn ghost" onclick="document.getElementById('modalRoot').innerHTML=''">Cancelar</button>
      <button class="btn danger" id="ctOk">Cortar</button></div>`);
  m.querySelector('#ctModo').onchange = e => m.querySelector('#ctFechaWrap').classList.toggle('hidden', e.target.value !== 'fecha');
  m.querySelector('#ctOk').onclick = async () => {
    const fechaFin = m.querySelector('#ctModo').value === 'fecha' ? m.querySelector('#ctFecha').value : null;
    try {
      await api('/api/compras/suscripciones/cortar', { method: 'POST', body: { id: r.id, fecha_fin: fechaFin } });
      closeModal(); toast('Cargo recurrente cortado', 'ok'); pintarRecurrentes();
    } catch (e) { toast(e.message, 'err'); }
  };
}
function editarRecurrente(r) {
  const m = modal(`<h3>Editar cargo recurrente</h3>
    <div class="field"><label>Nombre</label><input id="erNombre" value="${esc(r.nombre)}"></div>
    <div class="row c2">
      <div class="field"><label>Monto (${r.moneda})</label><input id="erMonto" type="number" step="any" min="0" value="${r.monto}"></div>
      <div class="field"><label>Día del mes</label><input id="erDia" type="number" min="1" max="31" value="${r.dia_mes}"></div>
    </div>
    <div class="field"><label>Notas</label><input id="erNotas" value="${esc(r.notas || '')}"></div>
    <p class="muted" style="font-size:12px">Para cambiar moneda, proveedor o cortarlo, usa los botones de la lista.</p>
    <div class="flex" style="margin-top:6px"><div class="spacer"></div>
      <button class="btn ghost" onclick="document.getElementById('modalRoot').innerHTML=''">Cancelar</button>
      <button class="btn gold" id="erOk">Guardar</button></div>`);
  m.querySelector('#erOk').onclick = async () => {
    try {
      await api('/api/compras/suscripciones/actualizar', { method: 'POST', body: {
        id: r.id, nombre: m.querySelector('#erNombre').value, monto: Number(m.querySelector('#erMonto').value) || 0,
        dia_mes: Number(m.querySelector('#erDia').value) || 1, notas: m.querySelector('#erNotas').value } });
      closeModal(); toast('Cargo recurrente actualizado ✓', 'ok'); pintarRecurrentes();
    } catch (e) { toast(e.message, 'err'); }
  };
}

/* ══════════════════ TAB: ETIQUETAS (hoja de stickers) ══════════════════ */
// Las etiquetas QR se imprimen en una impresora común sobre hojas carta de
// stickers. El backend recuerda qué stickers de la hoja abierta ya se usaron y
// reparte la cola solo en los libres; al confirmar que salieron bien, los marca.

async function refrescarBadgeEtq() {
  if (!puede('registrar')) return;
  try {
    const cola = (await api('/api/compras/etiquetas/estado')).plan.total;
    const b = $('#badgeEtq'); if (!b) return;
    b.textContent = cola; b.classList.toggle('hidden', !cola);
  } catch {}
}

async function encolarEtiqueta(productoId, codigo, cantidad) {
  await api('/api/compras/impresion/encolar', { method: 'POST',
    body: { producto_id: productoId, codigo, cantidad } });
  refrescarBadgeEtq();
}

RENDER.etiquetas = async () => {
  const s = $('#tab-etiquetas');
  if (!puede('registrar')) { s.innerHTML = soloLectura(); return; }
  s.innerHTML = `
    <div class="card">
      <h2>🏷️ Etiquetas QR en hoja de stickers</h2>
      <div class="sub">Se imprimen en cualquier impresora sobre hojas carta de stickers (<span id="etqFmt"></span>).
        El sistema recuerda qué stickers de la hoja ya se usaron y rellena solo los libres, así que puedes terminar una hoja antes de abrir otra.</div>
      <div class="row c2">
        <div>
          <div class="field"><label>Agregar etiquetas de un producto</label>
            <div class="flex"><div id="etqBusSlot" style="flex:1"></div>
              <input id="etqCant" type="number" min="1" max="500" value="1" style="max-width:74px" title="Cantidad"></div>
            <p class="muted" style="font-size:12px;margin-top:4px">Si el producto no tiene código, se le crea uno.</p></div>
          <label>Por imprimir</label>
          <div id="etqCola"></div>
        </div>
        <div>
          <label>Hoja actual · <span id="etqResumen"></span></label>
          <div id="etqHoja" class="hoja-vis"></div>
          <p class="muted" style="font-size:12px;margin-top:6px;text-align:center">
            Toca un sticker para marcarlo usado ▨ o libre ▢ · <b style="color:var(--gold)">■</b> = se imprime ahora</p>
        </div>
      </div>
      <p id="etqAviso" style="font-size:14px;margin:12px 0 10px"></p>
      <div class="flex wrap">
        <button class="btn gold" id="etqImprimir">🖨️ Imprimir etiquetas</button>
        <button class="btn ghost" id="etqNueva">📄 Empecé una hoja nueva</button>
      </div>
      <p class="muted" style="font-size:12px;margin-top:10px">Al imprimir: papel <b>Carta</b>, márgenes <b>Ninguno</b> y escala <b>100%</b> (no "Ajustar a la página").</p>
    </div>

    <details class="card" id="etqCalib">
      <summary><b>Si las etiquetas salen corridas: ajustar alineación</b></summary>
      <div style="margin-top:12px">
        <p class="sub">1) Imprime la <b>hoja de prueba en papel normal</b>. 2) Ponla encima de una hoja de stickers y mírala contra la luz.
          3) Si los cuadros quedan corridos, anota cuántos milímetros y ajusta: <b>+</b> mueve a la derecha / hacia abajo, <b>−</b> a la izquierda / hacia arriba.</p>
        <div class="row c3">
          <div class="field"><label>Mover a lo ancho (mm)</label><input id="fx_ajuste_x" type="number" step="0.1"></div>
          <div class="field"><label>Mover a lo alto (mm)</label><input id="fx_ajuste_y" type="number" step="0.1"></div>
          <div class="field"><label>&nbsp;</label><button class="btn ghost" id="etqPrueba" style="width:100%">🧪 Imprimir hoja de prueba</button></div>
        </div>
        <details style="margin:4px 0 12px"><summary class="muted" style="font-size:13px">Formato de la hoja (solo si usas otra marca de stickers)</summary>
          <div class="row c4" style="margin-top:10px">
            ${[['columnas', 'Columnas'], ['filas', 'Filas'], ['ancho', 'Ancho sticker (mm)'], ['alto', 'Alto sticker (mm)'],
               ['margen_izq', 'Margen izquierdo (mm)'], ['margen_sup', 'Margen superior (mm)'], ['paso_x', 'Distancia entre columnas (mm)'],
               ['paso_y', 'Distancia entre filas (mm)'], ['hoja_ancho', 'Ancho hoja (mm)'], ['hoja_alto', 'Alto hoja (mm)']]
              .map(([k, l]) => `<div class="field"><label>${l}</label><input id="fx_${k}" type="number" step="0.01"></div>`).join('')}
          </div>
          <button class="btn ghost sm" id="etqRestaurar">↺ Volver al formato Demarka 7001 (66 de 35×25 mm)</button>
        </details>
        <button class="btn gold sm" id="etqGuardarFmt">Guardar ajustes</button>
      </div>
    </details>`;

  const bus = buscador({
    items: CACHE.productos, placeholder: 'Buscar producto…',
    onPick: async it => {
      const cant = Math.max(1, Math.min(500, Number($('#etqCant').value) || 1));
      try {
        const p = (await api('/api/compras/productos/' + it.id)).producto;
        const cods = p.codigos || [];
        if (cods.length) {
          const cod = (cods.find(c => c.origen === 'propio') || cods[0]).codigo;
          await encolarEtiqueta(p.id, cod, cant);
        } else {
          await api('/api/compras/productos/generar-codigo', { method: 'POST',
            body: { producto_id: p.id, imprimir: true, cantidad: cant } });
          refrescarBadgeEtq();
        }
        toast(`${cant} etiqueta(s) de ${p.nombre} agregada(s) ✓`, 'ok');
        bus.reset(); $('#etqCant').value = 1;
        etqCargar();
      } catch (e) { toast(e.message, 'err'); }
    }
  });
  $('#etqBusSlot').appendChild(bus.wrap);

  $('#etqNueva').onclick = async () => {
    if (!confirm('¿Empezar una hoja nueva? La hoja actual se da por terminada (aunque le queden stickers libres).')) return;
    try { etqPintar(await api('/api/compras/etiquetas/nueva-hoja', { method: 'POST' })); toast('Hoja nueva lista ✓', 'ok'); }
    catch (e) { toast(e.message, 'err'); }
  };
  $('#etqImprimir').onclick = etqImprimir;
  $('#etqPrueba').onclick = async () => {
    try { const st = await api('/api/compras/etiquetas/estado'); await imprimirHTML(htmlEtiquetas(st.formato, null)); }
    catch (e) { toast(e.message, 'err'); }
  };
  $('#etqGuardarFmt').onclick = async () => {
    const campos = {};
    $$('#etqCalib input[id^="fx_"]').forEach(i => { if (i.value !== '') campos[i.id.slice(3)] = Number(i.value); });
    try { etqPintar(await api('/api/compras/etiquetas/formato', { method: 'POST', body: { campos } })); toast('Ajustes guardados ✓', 'ok'); }
    catch (e) { toast(e.message, 'err'); }
  };
  $('#etqRestaurar').onclick = async () => {
    try { etqPintar(await api('/api/compras/etiquetas/formato', { method: 'POST', body: { restaurar: true } })); toast('Formato Demarka 7001 restaurado ✓', 'ok'); }
    catch (e) { toast(e.message, 'err'); }
  };
  etqCargar();
};

async function etqCargar() {
  try { etqPintar(await api('/api/compras/etiquetas/estado')); } catch (e) { toast(e.message, 'err'); }
}

function etqPintar(st) {
  const f = st.formato, hoja = st.hoja, plan = st.plan;
  $('#etqFmt').textContent = f.nombre;
  Object.keys(f).forEach(k => { const i = $('#fx_' + k); if (i && document.activeElement !== i) i.value = f[k]; });

  // Vista de la hoja actual, a escala: qué está usado, libre y qué se imprimirá ahora.
  const usadas = new Set(hoja.usadas);
  const pag0 = plan.paginas[0];
  const planHoy = new Map((pag0 && !pag0.nueva ? pag0.etiquetas : []).map(e => [e.pos, e]));
  const pct = (mm, tot) => (mm / tot * 100).toFixed(3) + '%';
  const el = $('#etqHoja');
  el.style.aspectRatio = `${f.hoja_ancho} / ${f.hoja_alto}`;
  let html = '';
  for (let p = 0; p < f.total; p++) {
    const col = p % f.columnas, fila = Math.floor(p / f.columnas);
    const e = planHoy.get(p);
    const cls = e ? 'plan' : (usadas.has(p) ? 'usada' : '');
    const txt = e ? esc((e.nombre || '').slice(0, 14)) : (usadas.has(p) ? '' : String(p + 1));
    html += `<div class="c ${cls}" data-p="${p}" title="Sticker ${p + 1}${e ? ' · ' + esc(e.nombre) : (usadas.has(p) ? ' · usado' : ' · libre')}"
      style="left:${pct(f.margen_izq + col * f.paso_x, f.hoja_ancho)};top:${pct(f.margen_sup + fila * f.paso_y, f.hoja_alto)};
             width:${pct(f.ancho, f.hoja_ancho)};height:${pct(f.alto, f.hoja_alto)}">${txt}</div>`;
  }
  el.innerHTML = html;
  el.querySelectorAll('.c').forEach(c => c.onclick = async () => {
    const p = Number(c.dataset.p);
    try { etqPintar(await api('/api/compras/etiquetas/posiciones', { method: 'POST',
      body: { posiciones: [p], usada: !usadas.has(p) } })); }
    catch (e) { toast(e.message, 'err'); }
  });
  $('#etqResumen').textContent = `${hoja.libres} de ${hoja.total} libres`;

  // Cola por imprimir
  $('#etqCola').innerHTML = st.cola.length ? st.cola.map(j => `
    <div class="etq-item"><div style="flex:1;min-width:0"><b>${esc(j.producto_nombre)}</b>
      <div class="muted" style="font-size:12px">${esc(j.codigo)}</div></div>
      <input type="number" min="0" max="500" value="${j.cantidad}" data-cant="${j.id}" title="Cantidad (0 = quitar)">
      <div class="item-x" data-quitar="${j.id}" title="Quitar">✕</div></div>`).join('')
    : '<p class="muted" style="padding:8px 0">No hay etiquetas por imprimir. Agrégalas con el buscador de arriba, o desde Stock → Ver producto → 🏷️.</p>';
  const cambiar = async (id, cantidad) => {
    try { etqPintar(await api('/api/compras/etiquetas/cola', { method: 'POST', body: { id: +id, cantidad } })); refrescarBadgeEtq(); }
    catch (e) { toast(e.message, 'err'); }
  };
  $$('#etqCola [data-cant]').forEach(i => i.onchange = () => cambiar(i.dataset.cant, Number(i.value) || 0));
  $$('#etqCola [data-quitar]').forEach(b => b.onclick = () => cambiar(b.dataset.quitar, 0));

  // Qué va a pasar al imprimir
  const aviso = $('#etqAviso');
  $('#etqImprimir').disabled = !plan.total;
  if (!plan.total) { aviso.innerHTML = ''; }
  else {
    const enActual = pag0 && !pag0.nueva ? pag0.etiquetas.length : 0;
    const partes = [];
    if (enActual) partes.push(`<b>${enActual}</b> en la hoja actual`);
    if (plan.hojas_nuevas) partes.push(`${enActual ? 'el resto en ' : ''}<b>${plan.hojas_nuevas} hoja(s) nueva(s)</b>`);
    aviso.innerHTML = `Se imprimirán <b>${plan.total}</b> etiqueta(s): ${partes.join(' y ')}.` +
      (plan.paginas.length > 1 ? ` <span class="muted">Pon en la impresora ${enActual ? 'primero la hoja a medio usar y después ' : ''}${plan.hojas_nuevas} hoja(s) en blanco.</span>` : '');
  }
  const b = $('#badgeEtq'); if (b) { b.textContent = plan.total; b.classList.toggle('hidden', !plan.total); }
}

async function etqImprimir() {
  try {
    const st = await api('/api/compras/etiquetas/estado');   // plan fresco
    if (!st.plan.total) return toast('No hay etiquetas por imprimir', 'err');
    await imprimirHTML(htmlEtiquetas(st.formato, st.plan.paginas));
    const m = modal(`<h3>¿Salieron bien las etiquetas?</h3>
      <p class="muted" style="margin-bottom:14px">Si las <b>${st.plan.total}</b> etiquetas quedaron bien impresas, marco esos stickers como usados y salen de la cola.
        Si la impresora falló o cancelaste, no marco nada y puedes volver a imprimir.</p>
      <div class="flex"><div class="spacer"></div>
        <button class="btn ghost" id="etqNo">No, no se imprimieron</button>
        <button class="btn gold" id="etqSi">Sí, quedaron bien</button></div>`);
    m.querySelector('#etqNo').onclick = () => { closeModal(); toast('No se marcó nada', ''); };
    m.querySelector('#etqSi').onclick = async () => {
      try {
        const r = await api('/api/compras/etiquetas/confirmar', { method: 'POST', body: { firma: st.plan.firma } });
        closeModal(); etqPintar(r); toast(`${r.impresas} sticker(s) marcados como usados ✓`, 'ok');
      } catch (e) { closeModal(); toast(e.message, 'err'); etqCargar(); }
    };
  } catch (e) { toast(e.message, 'err'); }
}

// Documento de impresión, en milímetros reales. paginas=null → hoja de prueba de
// alineación (el contorno numerado de cada sticker, para calzarla contra la luz).
function htmlEtiquetas(f, paginas) {
  const W = f.hoja_ancho, H = f.hoja_alto;
  // Zona segura: casi ninguna impresora imprime en los ~4 mm del borde de la hoja.
  // Con el margen superior en 0 (Demarka 7001) la primera fila está pegada al borde,
  // así que el contenido de cada etiqueta se aleja del borde lo necesario y el QR
  // se achica un poco en esas filas en vez de salir cortado.
  const ZONA = 4.2, PAD = 1.6, COD = 3.0;
  const caja = (x, y) => {
    const t = Math.max(PAD, ZONA - y), b = Math.max(PAD, ZONA - (H - y - f.alto));
    const l = Math.max(PAD, ZONA - x), r = Math.max(PAD, ZONA - (W - x - f.ancho));
    const qr = Math.max(8, Math.min(f.alto - t - b - COD, (f.ancho - l - r) * 0.55));
    return { pad: `${t.toFixed(2)}mm ${r.toFixed(2)}mm ${b.toFixed(2)}mm ${l.toFixed(2)}mm`, qr: qr.toFixed(2) };
  };
  const xy = p => ({ x: f.margen_izq + (p % f.columnas) * f.paso_x + f.ajuste_x,
                     y: f.margen_sup + Math.floor(p / f.columnas) * f.paso_y + f.ajuste_y });
  const qrUrl = c => new URL(API + '/api/compras/qr/' + encodeURIComponent(c) + '.png', location.href).href;
  let cuerpo;
  if (!paginas) {
    let celdas = '';
    for (let p = 0; p < f.total; p++) {
      const { x, y } = xy(p);
      celdas += `<div class="guia" style="left:${x}mm;top:${y}mm"><span>${p + 1}</span><i class="h"></i><i class="v"></i></div>`;
    }
    cuerpo = `<div class="pag">${celdas}</div>`;
  } else {
    cuerpo = paginas.map(pg => `<div class="pag">` + pg.etiquetas.map(e => {
      const { x, y } = xy(e.pos);
      const k = caja(x, y);
      return `<div class="et" style="left:${x}mm;top:${y}mm;padding:${k.pad}">
        <div class="fila"><img class="qr" src="${qrUrl(e.codigo)}" style="width:${k.qr}mm;height:${k.qr}mm">
          <div class="nom" style="max-height:${k.qr}mm">${esc(e.nombre)}</div></div>
        <div class="cod">${esc(e.codigo)}</div></div>`;
    }).join('') + `</div>`).join('');
  }
  return `<!doctype html><html><head><meta charset="utf-8"><title>Etiquetas</title><style>
    @page { size: ${W}mm ${H}mm; margin: 0; }
    * { margin: 0; padding: 0; box-sizing: border-box; }
    html, body { width: ${W}mm; background: #fff; }
    .pag { position: relative; width: ${W}mm; height: ${H}mm; overflow: hidden; break-after: page; page-break-after: always; }
    .pag:last-child { break-after: auto; page-break-after: auto; }
    .et { position: absolute; width: ${f.ancho}mm; height: ${f.alto}mm; display: flex; flex-direction: column;
          overflow: hidden; font-family: Arial, Helvetica, sans-serif; color: #000; }
    .fila { display: flex; gap: 1.2mm; flex: 1; min-height: 0; align-items: flex-start; }
    .qr { flex: none; image-rendering: pixelated; }
    .nom { font-size: 6.3pt; line-height: 1.15; font-weight: 700; overflow: hidden; word-break: break-word; }
    .cod { font: 5.5pt 'Courier New', monospace; text-align: center; white-space: nowrap; overflow: hidden; margin-top: .5mm; }
    .guia { position: absolute; width: ${f.ancho}mm; height: ${f.alto}mm; border: .25mm solid #000;
            font: bold 9pt Arial, sans-serif; display: flex; align-items: center; justify-content: center; }
    .guia span { position: absolute; top: .8mm; left: 1.2mm; }
    .guia i { position: absolute; background: #000; }
    .guia .h { width: 4mm; height: .2mm; top: 50%; left: calc(50% - 2mm); }
    .guia .v { width: .2mm; height: 4mm; left: 50%; top: calc(50% - 2mm); }
  </style></head><body>${cuerpo}</body></html>`;
}

// Imprime un documento en un iframe oculto (sin ventanas emergentes) esperando a
// que carguen los QR; se resuelve cuando se cierra el cuadro de impresión.
function imprimirHTML(html) {
  return new Promise(resolve => {
    const fr = document.createElement('iframe');
    fr.style.cssText = 'position:fixed;right:0;bottom:0;width:0;height:0;border:0';
    document.body.appendChild(fr);
    const d = fr.contentDocument; d.open(); d.write(html); d.close();
    const imgs = [...d.images];
    Promise.all(imgs.map(i => i.complete ? 1 : new Promise(r => { i.onload = i.onerror = r; }))).then(() => {
      setTimeout(() => {
        fr.contentWindow.focus(); fr.contentWindow.print();
        setTimeout(() => { fr.remove(); resolve(); }, 400);
      }, 150);
    });
  });
}

/* ══════════════════ TAB: REPORTES ══════════════════ */
RENDER.reportes = async () => {
  const s = $('#tab-reportes');
  s.innerHTML = `
    <div class="card">
      <div class="flex wrap" style="margin-bottom:6px"><h2>Reportes de gasto</h2><div class="spacer"></div>
        <select id="rAmbito" style="max-width:230px">
          <option value="">Todo el gasto</option>
          <option value="operacion">Solo operación (insumos)</option>
          <option value="administracion">Solo administración (sueldos, impuestos)</option>
        </select>
        <input type="date" id="repDesde" style="max-width:160px"><input type="date" id="repHasta" style="max-width:160px">
        <button class="btn ghost sm" id="rFiltrar">Filtrar</button>
        <button class="btn gold sm" id="rExport">⬇ Excel</button></div>
      <div class="flex wrap" id="rPeriodos" style="gap:6px;margin-bottom:12px">
        ${PERIODOS.map(([k, l]) => `<button class="btn ghost sm" data-per="${k}">${l}</button>`).join('')}</div>
      <div id="rBody"></div>
    </div>`;
  const cargar = async () => {
    const q = new URLSearchParams();
    if ($('#repDesde').value) q.set('desde', $('#repDesde').value);
    if ($('#repHasta').value) q.set('hasta', $('#repHasta').value);
    if ($('#rAmbito').value) q.set('ambito', $('#rAmbito').value);
    try {
      const j = await api('/api/compras/reportes?' + q); const r = j.reporte;
      const porTipo = t => (r.por_tipo.find(x => x.label === t) || {}).total || 0;
      const porAmb = a => (r.por_ambito || []).find(x => x.label === a) || { total: 0, n: 0 };
      const oper = porAmb('operacion'), admin = porAmb('administracion'), sinCat = porAmb('sin_categoria');
      $('#rBody').innerHTML = `
        <div class="tiles">
          <div class="tile"><div class="n">${clp(r.total)}</div><div class="l">Gasto total</div></div>
          <div class="tile"><div class="n">${r.n_compras}</div><div class="l">Compras</div></div>
          <div class="tile" style="border-left:4px solid var(--gold)"><div class="n">${clp(oper.total)}</div><div class="l">🧰 Operación (insumos)</div></div>
          <div class="tile" style="border-left:4px solid var(--navy)"><div class="n">${clp(admin.total)}</div><div class="l">🏦 Administración</div></div>
          ${sinCat.total ? `<div class="tile"><div class="n">${clp(sinCat.total)}</div><div class="l">Sin categoría</div></div>` : ''}
        </div>
        <div class="tiles">
          <div class="tile"><div class="n">${clp(porTipo('fijo'))}</div><div class="l">Gastos fijos</div></div>
          <div class="tile"><div class="n">${clp(porTipo('variable'))}</div><div class="l">Gastos variables</div></div>
          <div class="tile"><div class="n">${clp(porTipo('recurrente'))}</div><div class="l">Recurrentes (mensual)</div></div>
        </div>
        ${barras('Por mes', r.por_mes, 'mes')}
        ${barrasCategoria(r.por_categoria)}
        ${barras('Por proveedor', r.por_proveedor.slice(0, 12), 'label')}`;
    } catch (e) { toast(e.message, 'err'); }
  };
  const marcar = k => $$('#rPeriodos [data-per]').forEach(b => {
    b.classList.toggle('gold', b.dataset.per === k); b.classList.toggle('ghost', b.dataset.per !== k); });
  const elegir = k => {
    const [d, h] = rangoPeriodo(k);
    $('#repDesde').value = d; $('#repHasta').value = h; marcar(k); cargar();
  };
  $$('#rPeriodos [data-per]').forEach(b => b.onclick = () => elegir(b.dataset.per));
  $('#rAmbito').onchange = cargar;
  $('#rFiltrar').onclick = () => { marcar(''); cargar(); };
  $('#rExport').onclick = () => {
    const q = new URLSearchParams();
    if ($('#repDesde').value) q.set('desde', $('#repDesde').value);
    if ($('#repHasta').value) q.set('hasta', $('#repHasta').value);
    descargarXlsx('/api/compras/export.xlsx?' + q);
  };
  elegir('mes');     // por defecto: el mes en curso
};

// Períodos rápidos de Reportes. La fecha de "hoy" se toma en hora de Chile y no la
// del reloj del PC, que puede estar corrido (misma razón que admin/fechas.py).
const PERIODOS = [['mes', 'Este mes'], ['mes_ant', 'Mes anterior'], ['12m', 'Últimos 12 meses'],
                  ['anio', 'Este año'], ['anio_ant', 'Año pasado'], ['todo', 'Todo']];
function hoyChile() {
  // 'en-CA' formatea como YYYY-MM-DD.
  return new Intl.DateTimeFormat('en-CA', { timeZone: 'America/Santiago' }).format(new Date());
}
function rangoPeriodo(k) {
  const hoy = hoyChile();
  const [y, m] = hoy.split('-').map(Number);
  const iso = (a, b, c) => `${a}-${String(b).padStart(2, '0')}-${String(c).padStart(2, '0')}`;
  const finMes = (a, b) => new Date(Date.UTC(a, b, 0)).getUTCDate();   // b = mes 1-12
  switch (k) {
    case 'mes': return [iso(y, m, 1), hoy];
    case 'mes_ant': { const a = m === 1 ? y - 1 : y, b = m === 1 ? 12 : m - 1; return [iso(a, b, 1), iso(a, b, finMes(a, b))]; }
    // 12 meses COMPLETOS contando el actual: si hoy es sep-2026, desde oct-2025.
    case '12m': { const a = m === 12 ? y : y - 1, b = m === 12 ? 1 : m + 1; return [iso(a, b, 1), hoy]; }
    case 'anio': return [iso(y, 1, 1), hoy];
    case 'anio_ant': return [iso(y - 1, 1, 1), iso(y - 1, 12, 31)];
    default: return ['', ''];
  }
}
function barras(titulo, data, key) {
  if (!data || !data.length) return '';
  const max = Math.max(1, ...data.map(d => d.total));
  return `<div class="field"><label>${titulo}</label>${data.map(d => `
    <div class="bar"><div class="lab">${esc(d[key])}</div>
      <div class="track"><div class="fill" style="width:${Math.round(d.total / max * 100)}%"></div></div>
      <div class="val">${clp(d.total)}</div></div>`).join('')}</div>`;
}
// Categorías separadas en dos bloques: operación vs administración (el gasto de
// insumos no se mezcla con sueldos/impuestos en el mismo listado).
function barrasCategoria(data) {
  if (!data || !data.length) return '';
  const max = Math.max(1, ...data.map(d => d.total));
  const bloque = (amb) => {
    const items = data.filter(d => (d.ambito || 'sin_categoria') === amb);
    if (!items.length) return '';
    const sub = items.reduce((a, d) => a + d.total, 0);
    return `<div class="field"><label>${AMBITO_LABEL[amb]} — ${clp(sub)}</label>${items.map(d => `
      <div class="bar"><div class="lab">${esc(d.label)}</div>
        <div class="track"><div class="fill" style="width:${Math.round(d.total / max * 100)}%;
          ${amb === 'administracion' ? 'background:var(--navy-light)' : ''}"></div></div>
        <div class="val">${clp(d.total)}</div></div>`).join('')}</div>`;
  };
  return bloque('operacion') + bloque('administracion') + bloque('sin_categoria');
}
async function descargarXlsx(path) {
  try {
    const r = await fetch(API + path, { headers: { 'X-Compras-Token': TOKEN } });
    if (!r.ok) throw new Error('No se pudo exportar');
    const blob = await r.blob(); const url = URL.createObjectURL(blob);
    const a = document.createElement('a'); a.href = url; a.download = 'compras.xlsx'; a.click(); URL.revokeObjectURL(url);
  } catch (e) { toast(e.message, 'err'); }
}

/* ══════════════════ TAB: ADMINISTRACIÓN ══════════════════ */
RENDER.admin = async () => {
  const s = $('#tab-admin');
  if (!puede('admin')) { s.innerHTML = soloLectura(); return; }
  s.innerHTML = `
    <div class="card"><div class="flex wrap"><h2>QR para pedir insumos</h2><div class="spacer"></div>
      <input id="qrNuevo" placeholder="Otra área" aria-label="Nombre del área" style="max-width:190px">
      <button class="btn gold sm" id="qrAdd">Crear QR</button></div>
      <div class="sub">Cada área pega su hoja en la pared. Al escanearla con el celular se abre la lista para pedir, sin usuario ni clave. Solo permite pedir: no muestra precios ni compras.</div>
      <div id="qrLista"></div></div>
    <div class="card"><div class="flex wrap"><h2>Categorías de gasto</h2><div class="spacer"></div>
      <input id="adCatNueva" placeholder="Nueva categoría" style="max-width:190px">
      <select id="adCatAmbito" style="max-width:150px"><option value="operacion">Operación</option><option value="administracion">Administración</option></select>
      <button class="btn gold sm" id="adCatAdd">Agregar</button></div>
      <div class="sub">Las de <b>Administración</b> (sueldos, honorarios, impuestos, seguros) quedan ocultas para el rol Inventario.</div>
      <div id="adCats" style="margin-top:12px"></div></div>
    <div class="card"><div class="flex"><h2>Proveedores</h2><div class="spacer"></div>
      <input id="adProvNuevo" placeholder="Nuevo proveedor" style="max-width:220px">
      <button class="btn gold sm" id="adProvAdd">Agregar</button></div>
      <div class="tablewrap" style="margin-top:12px"><table id="adProvs"></table></div></div>
    <div class="card"><div class="flex"><h2>Usuarios</h2><div class="spacer"></div>
      <button class="btn gold sm" id="adUserAdd">➕ Usuario</button></div>
      <div class="tablewrap" style="margin-top:12px"><table id="adUsers"></table></div></div>`;

  // categorías (agrupadas por ámbito, con selector para moverlas de grupo)
  const pintarCats = () => {
    const grupos = { operacion: [], administracion: [] };
    CACHE.categorias.forEach(c => (grupos[c.ambito] || grupos.operacion).push(c));
    $('#adCats').innerHTML = ['operacion', 'administracion'].map(amb => `
      <div class="field"><label>${AMBITO_LABEL[amb]}</label>
        ${grupos[amb].length ? grupos[amb].map(c => `
          <span class="pill" style="background:var(--light-bg);margin:0 6px 6px 0;display:inline-flex;gap:6px;align-items:center">
            ${esc(c.nombre)}
            <a href="#" data-mover="${c.id}" data-a="${amb === 'operacion' ? 'administracion' : 'operacion'}"
               title="Mover a ${amb === 'operacion' ? 'Administración' : 'Operación'}" style="text-decoration:none">⇄</a>
            <a href="#" data-arch="${c.id}" title="Archivar" style="text-decoration:none">✕</a></span>`).join('')
          : '<span class="muted">Ninguna.</span>'}</div>`).join('');
    $$('#adCats [data-arch]').forEach(a => a.onclick = async e => { e.preventDefault();
      try { await api('/api/compras/categorias/actualizar', { method: 'POST', body: { id: +a.dataset.arch, archivada: true } });
        await recargarCaches(); pintarCats(); } catch (er) { toast(er.message, 'err'); } });
    $$('#adCats [data-mover]').forEach(a => a.onclick = async e => { e.preventDefault();
      try { await api('/api/compras/categorias/actualizar', { method: 'POST', body: { id: +a.dataset.mover, ambito: a.dataset.a } });
        toast('Categoría movida ✓', 'ok'); await recargarCaches(); pintarCats(); } catch (er) { toast(er.message, 'err'); } });
  };
  pintarCats();
  $('#adCatAdd').onclick = async () => {
    const n = $('#adCatNueva').value.trim(); if (!n) return;
    try { await api('/api/compras/categorias', { method: 'POST', body: { nombre: n, ambito: $('#adCatAmbito').value } });
      $('#adCatNueva').value = ''; await recargarCaches(); pintarCats(); }
    catch (e) { toast(e.message, 'err'); }
  };

  // proveedores
  const pintarProvs = () => {
    $('#adProvs').innerHTML = `<tr><th>Nombre</th><th>RUT</th><th>Contacto</th><th></th></tr>` +
      CACHE.proveedores.map(p => `<tr><td>${esc(p.nombre)}${p.confidencial
          ? ' <span class="pill low" title="Sus pagos no los ve el rol Inventario">🔒 confidencial</span>' : ''}</td>
        <td>${esc(p.rut || '—')}</td><td>${esc(p.contacto || '—')}</td>
        <td class="right"><button class="btn ghost sm" data-ed="${p.id}">Editar</button>
          <button class="btn danger sm" data-delprov="${p.id}" title="Eliminar proveedor">🗑️</button></td></tr>`).join('');
    $$('#adProvs [data-ed]').forEach(b => b.onclick = () => editarProveedor(CACHE.proveedores.find(p => p.id == b.dataset.ed)));
    $$('#adProvs [data-delprov]').forEach(b => b.onclick = () => borrarProveedor(CACHE.proveedores.find(p => p.id == b.dataset.delprov)));
  };
  pintarProvs();
  $('#adProvAdd').onclick = async () => {
    const n = $('#adProvNuevo').value.trim(); if (!n) return;
    try { await api('/api/compras/proveedores', { method: 'POST', body: { nombre: n } }); $('#adProvNuevo').value = ''; await recargarCaches(); pintarProvs(); }
    catch (e) { toast(e.message, 'err'); }
  };

  // usuarios
  const pintarUsers = async () => {
    try { const j = await api('/api/compras/usuarios');
      $('#adUsers').innerHTML = `<tr><th>Nombre</th><th>Usuario</th><th>Compras</th><th>Tareas</th><th>Estado</th><th></th></tr>` +
        j.usuarios.map(u => `<tr><td>${esc(u.nombre)}</td><td>${esc(u.email)}</td>
          <td>${u.rol === 'equipo' ? '<span class="muted">sin acceso</span>' : `<span class="rolechip">${u.rol}</span>`}</td><td>${u.rol_tareas ? esc(ROLES_TAREAS_LABEL[u.rol_tareas]) + (u.puesto ? ' · ' + esc(PUESTOS_LABEL[u.puesto] || u.puesto) : '') : '<span class="muted">—</span>'}</td>
          <td>${u.activo ? '<span class="pill ok">activo</span>' : '<span class="pill low">inactivo</span>'}</td>
          <td class="right">
            <button class="btn ghost sm" data-eu="${u.id}" data-n="${esc(u.nombre)}" data-e="${esc(u.email)}" data-r="${u.rol}" data-p="${esc(u.puesto || '')}" data-rt="${esc(u.rol_tareas || '')}" data-a="${u.activo}">Editar</button>
            <button class="btn ghost sm" data-clave="${u.id}" data-n="${esc(u.nombre)}" title="Restablecer contraseña">🔑</button>
            ${u.id === ME.id ? '' : `<button class="btn danger sm" data-del="${u.id}" data-n="${esc(u.nombre)}" title="Eliminar usuario">🗑️</button>`}
          </td></tr>`).join('');
      $$('#adUsers [data-eu]').forEach(b => b.onclick = () => editarUsuario(b.dataset));
      $$('#adUsers [data-clave]').forEach(b => b.onclick = () => resetClave(b.dataset, pintarUsers));
      $$('#adUsers [data-del]').forEach(b => b.onclick = () => borrarUsuario(b.dataset, pintarUsers));
    } catch (e) { toast(e.message, 'err'); }
  };
  pintarUsers();
  $('#adUserAdd').onclick = () => nuevoUsuario(pintarUsers);
  const pedirQR = async body => {
    try { pintarQR((await api('/api/compras/qr-pedir', body ? { method: 'POST', body } : {})).areas); if (body) pintarUsers(); }
    catch (e) { toast(e.message, 'err'); }
  };
  const pintarQR = areas => {
    const faltan = ['Laboratorio', 'Clínica', 'Recepción'].filter(n => !areas.some(a => a.nombre === n));
    $('#qrLista').innerHTML = areas.map(a => `<div class="flex wrap" style="border-top:1px solid var(--line);padding:10px 0">
        ${a.qr ? `<img src="${a.qr}" alt="QR de ${esc(a.nombre)}" width="84" height="84">` : ''}<b style="flex:1 1 140px">${esc(a.nombre)}</b>
        ${a.qr ? `<button class="btn gold sm" data-qrimp="${a.id}">Imprimir hoja</button>` : ''}
        <button class="btn ghost sm" data-qrnew="${a.id}">${a.qr ? 'Cambiar QR' : 'Crear QR'}</button></div>`).join('')
      + (faltan.length ? `<div class="flex wrap" style="border-top:1px solid var(--line);padding-top:12px">${faltan.map(n =>
        `<button class="btn ghost sm" data-qrarea="${n}">Crear QR de ${n}</button>`).join('')}</div>` : '');
    $$('#qrLista [data-qrarea]').forEach(b => b.onclick = () => { b.disabled = true; pedirQR({ nombre: b.dataset.qrarea }); });
    $$('#qrLista [data-qrimp]').forEach(b => b.onclick = () => imprimirHTML(hojaQR(areas.find(a => a.id === +b.dataset.qrimp))));
    $$('#qrLista [data-qrnew]').forEach(b => b.onclick = () => {
      const a = areas.find(x => x.id === +b.dataset.qrnew);
      if (!a.qr || confirm(`La hoja impresa de ${a.nombre} dejará de servir y habrá que imprimir la nueva. ¿Cambiar el QR?`)) pedirQR({ id: a.id });
    });
  };
  $('#qrAdd').onclick = () => { const n = $('#qrNuevo').value.trim(); if (n) { $('#qrNuevo').value = ''; pedirQR({ nombre: n }); } };
  pedirQR();
};

// Hoja carta para pegar en la pared.
function hojaQR(a) {
  return `<!DOCTYPE html><html lang="es"><head><meta charset="utf-8"><title>QR ${esc(a.nombre)}</title><style>
    @page{size:letter;margin:18mm} *{box-sizing:border-box;margin:0;padding:0}
    body{font-family:'Segoe UI',Arial,sans-serif;color:#1A2E4A;text-align:center}
    h1{font-size:44pt;line-height:1.1} h2{font-size:26pt;font-weight:600;margin-top:4mm}
    img{width:120mm;height:120mm;margin:6mm 0}
    ol{display:inline-block;text-align:left;font-size:20pt;line-height:1.6;padding-left:10mm}
  </style></head><body><h1>¿Falta algo?</h1><h2>Pedir insumos · ${esc(a.nombre)}</h2>
    <img src="${a.qr}" alt=""><br><ol><li>Escanea con la cámara del celular.</li><li>Busca lo que falta.</li><li>Toca Pedir.</li></ol></body></html>`;
}

function editarProveedor(p) {
  const m = modal(`<h3>Editar proveedor</h3>
    <div class="field"><label>Nombre</label><input id="epN" value="${esc(p.nombre)}"></div>
    <div class="row c2"><div class="field"><label>RUT</label><input id="epR" value="${esc(p.rut || '')}"></div>
      <div class="field"><label>Contacto</label><input id="epC" value="${esc(p.contacto || '')}"></div></div>
    <div class="row c2"><div class="field"><label>Correo para pedidos</label><input id="epMail" type="email" value="${esc(p.email_pedido || '')}"></div>
      <div class="field"><label>WhatsApp para pedidos</label><input id="epWa" value="${esc(p.whatsapp_pedido || '')}"></div></div>
    <div class="field"><label>Tienda en línea</label><input id="epWeb" type="url" value="${esc(p.web_pedido || '')}" placeholder="https://…"></div>
    <div class="field"><label>Notas</label><textarea id="epNotas" rows="2">${esc(p.notas || '')}</textarea></div>
    ${ME.rol === 'admin' ? `<label style="display:flex;gap:8px;align-items:flex-start;margin:4px 0 8px;cursor:pointer">
      <input type="checkbox" id="epConf" ${p.confidencial ? 'checked' : ''} style="margin-top:3px">
      <span>🔒 <b>Confidencial</b><br><span class="muted" style="font-size:12px">Sus pagos y el proveedor mismo
      no los ve el rol <b>Inventario</b>, aunque se anoten en una categoría de operación.
      Para sueldos, honorarios de doctores, SII, Previred o servicios externos privados.</span></span></label>` : ''}
    <div class="flex" style="margin-top:6px"><div class="spacer"></div>
      <button class="btn ghost" onclick="document.getElementById('modalRoot').innerHTML=''">Cancelar</button>
      <button class="btn gold" id="epOk">Guardar</button></div>`);
  m.querySelector('#epOk').onclick = async () => {
    const body = { id: p.id, nombre: m.querySelector('#epN').value, rut: m.querySelector('#epR').value, contacto: m.querySelector('#epC').value, notas: m.querySelector('#epNotas').value,
      email_pedido: m.querySelector('#epMail').value, whatsapp_pedido: m.querySelector('#epWa').value, web_pedido: m.querySelector('#epWeb').value };
    // Solo se manda si la casilla existe (admin): el servidor rechaza el cambio a otro rol.
    const conf = m.querySelector('#epConf');
    if (conf) body.confidencial = conf.checked;
    try { await api('/api/compras/proveedores/actualizar', { method: 'POST', body });
      closeModal(); toast('Proveedor actualizado ✓', 'ok'); await recargarCaches(); RENDER.admin();
    } catch (e) { toast(e.message, 'err'); }
  };
}

async function borrarProveedor(p) {
  let uso;
  try { uso = (await api(`/api/compras/proveedores/${p.id}/uso`)).uso; }
  catch (e) { toast(e.message, 'err'); return; }
  const partes = [['compras', 'compra(s)'], ['recurrentes', 'cargo(s) recurrente(s)'], ['gastos_fijos', 'gasto(s) fijo(s)']]
    .filter(([k]) => uso[k]).map(([k, txt]) => `<b>${uso[k]}</b> ${txt}`);
  // Si es confidencial, sus pagos solo pueden ir a otro confidencial (lo exige el servidor).
  const destinos = CACHE.proveedores.filter(o => o.id !== p.id && (!p.confidencial || o.confidencial));
  const m = modal(`<h3>Eliminar proveedor</h3>
    <p>Vas a eliminar <b>${esc(p.nombre)}</b>. No se puede deshacer.</p>
    ${partes.length ? `<p>Tiene ${partes.join(', ')}. Los pagos no se borran: elige dónde quedan.</p>
      <div class="field"><label>Pasarlos a</label><select id="bpDest">
        <option value="">— elige —</option>
        ${destinos.map(o => `<option value="${o.id}">${esc(o.nombre)}</option>`).join('')}
        ${!p.confidencial && !uso.gastos_fijos ? '<option value="sin">Dejarlos sin proveedor</option>' : ''}
      </select></div>
      <p class="muted" style="font-size:12px">${p.confidencial
        ? 'Es confidencial: solo pueden pasar a otro proveedor confidencial.'
        : 'Si el proveedor correcto todavía no existe, cancela y créalo primero (o usa Editar para corregir este).'}</p>`
      : '<p class="muted">No tiene ningún pago anotado.</p>'}
    <div class="flex" style="margin-top:6px"><div class="spacer"></div>
      <button class="btn ghost" onclick="document.getElementById('modalRoot').innerHTML=''">Cancelar</button>
      <button class="btn danger" id="bpOk">Eliminar</button></div>`);
  m.querySelector('#bpOk').onclick = async () => {
    const body = { id: p.id };
    if (partes.length) {
      const v = m.querySelector('#bpDest').value;
      if (!v) { toast('Elige dónde quedan los pagos', 'err'); return; }
      if (v === 'sin') body.sin_proveedor = true; else body.destino_id = +v;
    }
    try { await api('/api/compras/proveedores/eliminar', { method: 'POST', body });
      closeModal(); toast('Proveedor eliminado ✓', 'ok'); await recargarCaches(); RENDER.admin();
    } catch (e) { toast(e.message, 'err'); }
  };
}

function nuevoUsuario(despues) {
  const m = modal(`<h3>Nuevo usuario</h3>
    <div class="field"><label>Nombre de la persona</label><input id="nuN" placeholder="Ej: María Pérez"></div>
    <div class="field"><label>Usuario para entrar</label><input id="nuE" type="text" placeholder="Ej: maria (no necesita ser un correo)">
      <p class="muted" style="font-size:12px;margin-top:4px">Mínimo 3 caracteres, sin espacios. Puede ser un correo si prefieres.</p></div>
    <div class="field"><label>Contraseña</label><input id="nuP" type="password" placeholder="Mínimo 6 caracteres"></div>
    <div class="field"><label>Acceso a Compras</label><select id="nuR">${optsRoles('registro')}</select></div>
    <div class="row c2"><div class="field"><label>Acceso a Tareas</label><select id="nuRt">${optsRolTareas('')}</select></div>
      <div class="field"><label>Puesto</label><select id="nuPu">${optsPuesto('')}</select></div></div>
    <div class="flex" style="margin-top:6px"><div class="spacer"></div>
      <button class="btn ghost" onclick="document.getElementById('modalRoot').innerHTML=''">Cancelar</button>
      <button class="btn gold" id="nuOk">Crear</button></div>`);
  m.querySelector('#nuOk').onclick = async () => {
    try { await api('/api/compras/usuarios', { method: 'POST', body: { nombre: m.querySelector('#nuN').value, email: m.querySelector('#nuE').value, password: m.querySelector('#nuP').value, rol: m.querySelector('#nuR').value, puesto: m.querySelector('#nuPu').value, rol_tareas: m.querySelector('#nuRt').value } });
      closeModal(); toast('Usuario creado ✓', 'ok'); despues();
    } catch (e) { toast(e.message, 'err'); }
  };
}

function resetClave(ds, despues) {
  const m = modal(`<h3>Restablecer contraseña</h3>
    <p class="muted" style="margin-bottom:14px">Define una contraseña nueva para <b>${esc(ds.n)}</b>. Se cerrarán sus sesiones abiertas y deberá entrar con la clave nueva.</p>
    <div class="field"><label>Contraseña nueva</label><input id="rcP" type="password" placeholder="Mínimo 6 caracteres"></div>
    <div class="flex" style="margin-top:6px"><div class="spacer"></div>
      <button class="btn ghost" onclick="document.getElementById('modalRoot').innerHTML=''">Cancelar</button>
      <button class="btn gold" id="rcOk">Restablecer</button></div>`);
  m.querySelector('#rcP').focus();
  m.querySelector('#rcOk').onclick = async () => {
    const pw = m.querySelector('#rcP').value;
    if (pw.length < 6) return toast('La contraseña debe tener al menos 6 caracteres', 'err');
    try { await api('/api/compras/usuarios/actualizar', { method: 'POST', body: { id: +ds.clave, password: pw } });
      closeModal(); toast('Contraseña restablecida ✓ — avísale la nueva clave', 'ok'); despues();
    } catch (e) { toast(e.message, 'err'); }
  };
}

function borrarUsuario(ds, despues) {
  const m = modal(`<h3>Eliminar usuario</h3>
    <p class="muted" style="margin-bottom:14px">Se eliminará el acceso de <b>${esc(ds.n)}</b>. Lo que haya registrado (compras, movimientos de stock, solicitudes) se conserva en el historial.</p>
    <div class="flex" style="margin-top:6px"><div class="spacer"></div>
      <button class="btn ghost" onclick="document.getElementById('modalRoot').innerHTML=''">Cancelar</button>
      <button class="btn danger" id="buOk">Eliminar</button></div>`);
  m.querySelector('#buOk').onclick = async () => {
    try { await api('/api/compras/usuarios/eliminar', { method: 'POST', body: { id: +ds.del } });
      closeModal(); toast('Usuario eliminado ✓', 'ok'); despues();
    } catch (e) { toast(e.message, 'err'); }
  };
}
function editarUsuario(ds) {
  const m = modal(`<h3>Editar usuario</h3>
    <div class="field"><label>Nombre de la persona</label><input id="euN" value="${esc(ds.n)}"></div>
    <div class="field"><label>Usuario para entrar</label><input id="euE" value="${esc(ds.e || '')}"></div>
    <div class="field"><label>Acceso a Compras</label><select id="euR">${optsRoles(ds.r)}</select></div>
    <div class="row c2"><div class="field"><label>Acceso a Tareas</label><select id="euRt">${optsRolTareas(ds.rt)}</select></div>
      <div class="field"><label>Puesto</label><select id="euPu">${optsPuesto(ds.p)}</select></div></div>
    <div class="field"><label>Estado</label><select id="euA"><option value="1" ${ds.a == 'true' || ds.a == '1' ? 'selected' : ''}>Activo</option><option value="0" ${ds.a == 'false' || ds.a == '0' ? 'selected' : ''}>Inactivo</option></select></div>
    <div class="field"><label>Nueva contraseña (opcional)</label><input id="euP" type="password" placeholder="Dejar vacío para no cambiar"></div>
    <div class="flex" style="margin-top:6px"><div class="spacer"></div>
      <button class="btn ghost" onclick="document.getElementById('modalRoot').innerHTML=''">Cancelar</button>
      <button class="btn gold" id="euOk">Guardar</button></div>`);
  m.querySelector('#euOk').onclick = async () => {
    try { const body = { id: +ds.eu, nombre: m.querySelector('#euN').value, rol: m.querySelector('#euR').value, puesto: m.querySelector('#euPu').value, rol_tareas: m.querySelector('#euRt').value, activo: m.querySelector('#euA').value === '1' };
      const usr = m.querySelector('#euE').value.trim(); if (usr && usr !== ds.e) body.email = usr;
      const pw = m.querySelector('#euP').value; if (pw) body.password = pw;
      await api('/api/compras/usuarios/actualizar', { method: 'POST', body });
      closeModal(); toast('Usuario actualizado ✓', 'ok'); RENDER.admin();
    } catch (e) { toast(e.message, 'err'); }
  };
}

function soloLectura() {
  return `<div class="card empty">No tienes permiso para esta sección.<br><span class="muted">Tu rol es «${esc(ME?.rol || '')}».</span></div>`;
}

// arrancar
boot();
