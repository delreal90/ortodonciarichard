"""
test_pedidos.py - Del chat «Insumos» a un pedido listo para confirmar.

Cero red, cero correo. Base SQLite temporal (la de test_compras).

    cd admin && python test_pedidos.py

Lo que duele si falla: pedir dos veces lo mismo, mostrarle un proveedor confidencial a
quien no debe verlo, y que una medida («Niti 018») se lea como cantidad.
"""

import io
import os
import unittest

from test_compras import _Base, compras   # deja la base temporal configurada
import pedidos


class TestLeerChat(_Base):

    def setUp(self):
        super().setUp()
        self.p = {n: compras.crear_producto(n) for n in (
            'Elásticos 4.8 Heavy 3/16 Látex', 'Elásticos 3.2 Heavy 1/8 Látex', 'Minitornillos 1.6x12',
            'Minitornillos 1.6x10', 'Láminas Digitrack', 'Arcos Niti 17x25 Sup', 'Bioindicador')}

    def _una(self, texto):
        r = pedidos.interpretar(texto)
        self.assertEqual(len(r), 1, r)
        return r[0]

    def test_reconoce_con_faltas_y_coma_decimal(self):
        self.assertEqual(self._una('Comprar elaticos 4,8 heavy')['producto_id'],
                         self.p['Elásticos 4.8 Heavy 3/16 Látex'])

    def test_cantidad_entre_parentesis(self):
        r = self._una('Mini tornillos 1.6x12 (35)')
        self.assertEqual((r['producto_id'], r['cantidad']), (self.p['Minitornillos 1.6x12'], 35))

    def test_cantidad_al_principio(self):
        r = self._una('30 bioindicadores comprar por favor')
        self.assertEqual((r['producto_id'], r['cantidad']), (self.p['Bioindicador'], 30))

    def test_una_medida_no_es_cantidad_ni_calza_con_otra(self):
        r = self._una('Niti 018 superior')
        self.assertIsNone(r['cantidad'])
        self.assertIsNone(r['producto_id'])

    def test_quedan_es_aviso_y_no_cantidad(self):
        r = self._una('Comprar laminas digitrack\nQuedan 5 paquetes')
        self.assertEqual((r['producto_id'], r['cantidad']), (self.p['Láminas Digitrack'], None))
        self.assertIn('5', r['aviso'])

    def test_ignora_nombres_fechas_y_horas(self):
        r = self._una('martes, 15 dic\nPersona De Prueba\n15 dic, 12:11\nElasticos 3.2 heavy\nResponder')
        self.assertEqual(r['texto'], 'Elasticos 3.2 heavy')

    def test_superior_e_inferior_y_comas_son_dos(self):
        self.assertEqual(len(pedidos.interpretar('Niti 018 superior e inferior')), 2)
        self.assertEqual(len(pedidos.interpretar('alcohol isopropilico, láminas plus')), 2)

    def test_lo_que_no_existe_se_muestra_igual(self):
        r = self._una('Mascara delaire')
        self.assertEqual((r['producto_id'], r['candidatos']), (None, []))


class TestSeguimiento(_Base):

    def setUp(self):
        super().setUp()
        self.prov = compras.crear_proveedor('Nexo Dental')
        self.prod = compras.crear_producto('Bioindicador')
        self._comprar(self.prov, 1980)
        compras.crear_solicitud([{'producto_id': self.prod, 'cantidad': 30}])
        self.sid = self._activa()['id']

    def _comprar(self, prov, precio):
        return compras.crear_compra({'fecha': '2026-07-01', 'proveedor_id': prov},
                                    [{'producto_id': self.prod, 'cantidad': 1, 'precio_unitario': precio}])

    def _activa(self):
        t = pedidos.tablero()
        return next(iter([i for g in t['grupos'] for i in g['items']] + t['pedidos']), None)

    def test_agrupa_por_el_proveedor_de_la_ultima_compra(self):
        g = pedidos.tablero()['grupos'][0]
        self.assertEqual((g['proveedor'], g['total_ref']), ('Nexo Dental', 59400))
        self.assertIn('30 unidades: Bioindicador', g['cuerpo'])

    def test_proveedor_confidencial_nunca_aparece(self):
        compras.actualizar_proveedor(self.prov, confidencial=True)
        self.assertIsNone(self._activa()['proveedor_id'])
        self.assertNotIn('Nexo', str(pedidos.tablero()) + pedidos.resumen()['html'])
        with self.assertRaises(ValueError):
            pedidos.editar(self.sid, {'proveedor_id': self.prov})

    def test_pedido_no_se_vuelve_a_pedir_ni_a_sugerir(self):
        pedidos.marcar_pedido([self.sid])
        self.assertEqual(compras.crear_solicitud([{'producto_id': self.prod, 'cantidad': 5}]), 0)
        self.assertEqual(len(pedidos.ya_pedidos([self.prod])), 1)
        self.assertEqual(compras.contar_pendientes(), 0)

    def test_registrar_la_compra_cierra_lo_pedido_y_borrarla_lo_devuelve(self):
        pedidos.marcar_pedido([self.sid])
        cid = self._comprar(self.prov, 2000)
        self.assertIsNone(self._activa())
        compras.eliminar_compra(cid)
        self.assertEqual(self._activa()['estado'], 'pedido')

    def test_volver_a_pendiente(self):
        pedidos.marcar_pedido([self.sid])
        pedidos.volver_a_pendiente(self.sid)
        self.assertEqual(self._activa()['estado'], 'pendiente')
        pedidos.marcar_llegado(self.sid)
        self.assertIsNone(self._activa())
        pedidos.volver_a_pendiente(self.sid)
        self.assertEqual(self._activa()['estado'], 'pendiente')

    def test_no_quedan_dos_activas_del_mismo_producto(self):
        pedidos.marcar_llegado(self.sid)
        compras.crear_solicitud([{'producto_id': self.prod, 'cantidad': 1}])
        with self.assertRaises(ValueError):
            pedidos.volver_a_pendiente(self.sid)

    def test_eliminar_proveedor_pasa_solicitudes_y_enlaces(self):
        otro = compras.crear_proveedor('Nexo')
        pedidos.editar(self.sid, {'proveedor_id': self.prov, 'url': 'https://nexo.cl/a'})
        compras.eliminar_proveedor(self.prov, destino_id=otro)
        a = self._activa()
        self.assertEqual((a['proveedor_id'], a['url']), (otro, 'https://nexo.cl/a'))

    def test_se_puede_borrar_un_usuario_que_pidio(self):
        compras.crear_usuario('adm', 'Adm', 'clave-larga-123', rol='admin')
        uid = compras.crear_usuario('ana', 'Ana', 'clave-larga-123', rol='registro')
        pedidos.marcar_pedido([self.sid], uid)
        compras.eliminar_usuario(uid)
        self.assertEqual(self._activa()['estado'], 'pedido')

    def test_migracion_idempotente(self):
        compras.init_db()
        self.assertEqual(self._activa()['id'], self.sid)

    def test_valores_malos(self):
        for campos in ({'cantidad': 0}, {'cantidad': 'nan'},
                       {'proveedor_id': self.prov, 'url': 'javascript:alert(1)'}):
            with self.subTest(campos=campos), self.assertRaises(ValueError):
                pedidos.editar(self.sid, campos)


class TestCarrito(unittest.TestCase):

    def _it(self, n, url, cant=2):
        return {'producto_nombre': n, 'url': url, 'cantidad_sugerida': cant}

    def test_shopify_junta_todo_en_un_enlace(self):
        c = pedidos.carrito([self._it('A', 'https://t.cl/products/a?variant=11'),
                             self._it('B', 'https://t.cl/products/b?variant=22', 5)])
        self.assertEqual(c['completos'][0]['url'], 'https://t.cl/cart/11:2,22:5')

    def test_woocommerce_lleva_la_cantidad(self):
        c = pedidos.carrito([self._it('A', 'https://t.cl/tienda/?add-to-cart=9', 3)])
        self.assertEqual(c['enlaces'][0]['url'], 'https://t.cl/tienda/?add-to-cart=9&quantity=3')

    def test_otra_tienda_y_sin_enlace(self):
        c = pedidos.carrito([self._it('A', 'https://articulo.mercadolibre.cl/x'), self._it('B', '')])
        self.assertFalse(c['enlaces'][0]['agrega'])
        self.assertEqual(c['sin_enlace'], ['B'])


class TestCorreoYRutas(_Base):

    @classmethod
    def setUpClass(cls):
        os.environ['DENTIDESK_ENABLED'] = 'false'
        os.environ.pop('RENDER', None)
        import server
        cls.app = server.app.test_client()

    def setUp(self):
        super().setUp()
        self.h = {r: {'X-Compras-Token': compras.crear_sesion(
            compras.crear_usuario(r, r, 'clave-larga-123', rol=r))} for r in ('solicitante', 'inventario')}
        compras.crear_solicitud([{'producto_id': compras.crear_producto('Hilo <b>'), 'cantidad': 1}])

    def test_html_escapa_y_vacio_lo_dice(self):
        r = pedidos.resumen()
        self.assertEqual(r['pendientes'], 1)
        self.assertIn('Hilo &lt;b&gt;', r['html'])
        self.assertIn('No hay nada pendiente', pedidos.resumen_html([], []))

    def test_resumen_exige_llave(self):
        os.environ['ADMIN_TOKEN'] = 'prueba'
        try:
            self.assertEqual(self.app.get('/api/compras/pendientes/resumen').status_code, 403)
            r = self.app.get('/api/compras/pendientes/resumen', headers={'X-Admin-Token': 'prueba'})
            self.assertEqual(r.get_json()['pendientes'], 1)
        finally:
            os.environ.pop('ADMIN_TOKEN')

    def test_solicitante_ve_pero_no_marca_pedido(self):
        r = self.app.get('/api/compras/pedidos', headers=self.h['solicitante'])
        sid = r.get_json()['grupos'][0]['items'][0]['id']
        for rol, espera in (('solicitante', 403), ('inventario', 200)):
            r = self.app.post('/api/compras/pedidos/marcar', headers=self.h[rol], json={'ids': [sid]})
            self.assertEqual(r.status_code, espera)

    def test_contacto_de_pedidos_se_valida(self):
        pid = compras.crear_proveedor('GAC')
        ruta, h = '/api/compras/proveedores/actualizar', self.h['inventario']
        self.assertEqual(self.app.post(ruta, headers=h, json={'id': pid, 'email_pedido': 'no-es'}).status_code, 400)
        self.assertEqual(self.app.post(ruta, headers=h, json={'id': pid, 'whatsapp_pedido': '9 1234 5678'}).status_code, 200)
        self.assertEqual([p['whatsapp_pedido'] for p in compras.listar_proveedores() if p['id'] == pid], ['56912345678'])


class TestPedirInsumos(_Base):
    """Lo que reemplaza al chat: nadie le borra el pedido a otro."""

    def setUp(self):
        super().setUp()
        self.ana = compras.crear_usuario('ana', 'Ana', 'clave-larga-123', rol='pedidos')
        self.eva = compras.crear_usuario('eva', 'Eva', 'clave-larga-123', rol='pedidos')
        self.g = compras.crear_producto('Guantes M')

    def _pide(self, quien, cant, **k):
        return compras.crear_solicitud([{'producto_id': self.g, 'cantidad': cant, **k}], quien)

    def _fila(self):
        t = pedidos.tablero()
        return next((i for g in t['grupos'] for i in g['items']), None)

    def _linea(self, quien):
        return pedidos.mios(quien)[0]

    def test_el_segundo_pedido_se_suma_y_no_borra_al_primero(self):
        self._pide(self.ana, 10)
        self._pide(self.eva, 5, nota='box 2')
        f = self._fila()
        self.assertEqual(f['cantidad_sugerida'], 15)
        self.assertEqual([(p['nombre'], p['cantidad']) for p in f['personas']], [('Ana', 10), ('Eva', 5)])

    def test_pedir_de_nuevo_corrige_lo_propio(self):
        self._pide(self.ana, 10)
        self._pide(self.eva, 5)
        self._pide(self.ana, 4)
        self.assertEqual(self._fila()['cantidad_sugerida'], 9)
        self.assertEqual(len(self._fila()['personas']), 2)

    def test_retirar_lo_propio_deja_lo_del_otro(self):
        self._pide(self.ana, 10)
        self._pide(self.eva, 5)
        pedidos.anular(self._linea(self.ana)['id'], self.ana)
        self.assertEqual(self._fila()['cantidad_sugerida'], 5)
        pedidos.anular(self._linea(self.eva)['id'], self.eva)
        self.assertIsNone(self._fila())

    def test_nadie_retira_lo_ajeno_ni_lo_ya_pedido(self):
        self._pide(self.ana, 10)
        lid = self._linea(self.ana)['id']
        with self.assertRaises(ValueError):
            pedidos.anular(lid, self.eva)
        pedidos.marcar_pedido([self._fila()['id']])
        with self.assertRaises(ValueError):
            pedidos.anular(lid, self.ana)
        self.assertEqual(self._linea(self.ana)['estado'], 'pedido')

    def test_queda_poco_no_inventa_cantidad_y_un_numero_la_define(self):
        self._pide(self.ana, None)
        self.assertEqual(self._fila()['sin_cantidad'], 1)
        self.assertIn('Queda poco', pedidos.resumen()['html'])
        self._pide(self.eva, 8)
        f = self._fila()
        self.assertEqual((f['sin_cantidad'], f['cantidad_sugerida']), (0, 8))
        pedidos.anular(self._linea(self.eva)['id'], self.eva)
        self.assertEqual(self._fila()['sin_cantidad'], 1)

    def test_lo_que_ajusta_quien_compra_se_respeta(self):
        self._pide(self.ana, 10)
        pedidos.editar(self._fila()['id'], {'cantidad': 50})
        self._pide(self.eva, 5)
        self.assertEqual(self._fila()['cantidad_sugerida'], 55)

    def test_urgente_va_primero_y_sale_en_el_correo(self):
        compras.crear_solicitud([{'producto_id': compras.crear_producto('Algodón'), 'cantidad': 1}], self.ana)
        self._pide(self.eva, 1, urgente=True)
        self.assertEqual(self._fila()['producto_nombre'], 'Guantes M')
        self.assertIn('URGENTE', pedidos.resumen()['html'])

    def test_cantidades_malas_se_rechazan(self):
        for c in (-1, 'nan', 'inf', 'mucho'):
            with self.subTest(c=c), self.assertRaises(ValueError):
                self._pide(self.ana, c)
        self.assertIsNone(self._fila())

    def test_estado_llego_y_compra_borrada(self):
        self._pide(self.ana, 2)
        pedidos.marcar_pedido([self._fila()['id']])
        cid = compras.crear_compra({'fecha': '2026-07-01'},
                                   [{'producto_id': self.g, 'cantidad': 2, 'precio_unitario': 10}])
        self.assertEqual(self._linea(self.ana)['estado'], 'llego')
        compras.eliminar_compra(cid)
        self.assertEqual(self._linea(self.ana)['estado'], 'pedido')

    def test_fuera_de_catalogo_se_asocia_sin_perder_quien_lo_pidio(self):
        self._pide(self.eva, 5)
        lid = pedidos.pedir_libre(self.ana, 'Guantes talla M', 3)
        self.assertEqual(compras.contar_pendientes(), 2)
        self.assertEqual(self._linea(self.ana)['estado'], 'por_revisar')
        self.assertIn('Guantes talla M', pedidos.resumen()['html'])
        pedidos.asociar(lid, self.g)
        self.assertEqual((self._fila()['cantidad_sugerida'], len(self._fila()['personas'])), (8, 2))
        self.assertEqual((self._linea(self.ana)['estado'], compras.contar_pendientes()), ('pendiente', 1))
        with self.assertRaises(ValueError):
            pedidos.asociar(lid, self.g)

    def test_asociar_a_algo_que_ya_viene_en_camino(self):
        self._pide(self.eva, 5)
        pedidos.marcar_pedido([self._fila()['id']])
        pedidos.asociar(pedidos.pedir_libre(self.ana, 'Guantes', None), self.g)
        self.assertEqual((self._linea(self.ana)['estado'], self._fila()), ('pedido', None))

    def test_descartar_exige_motivo_y_lo_ve_quien_pidio(self):
        lid = pedidos.pedir_libre(self.ana, 'Cafetera')
        with self.assertRaises(ValueError):
            pedidos.descartar(lid, ' ')
        pedidos.descartar(lid, 'No es un insumo')
        self.assertEqual(self._linea(self.ana)['descartado'], 'No es un insumo')
        self.assertEqual(pedidos.libres(), [])

    def test_fusionar_con_uno_en_camino_no_lo_pide_dos_veces(self):
        otro = compras.crear_producto('Guantes talla M')
        self._pide(self.ana, 5)
        pedidos.marcar_pedido([self._fila()['id']])
        compras.crear_solicitud([{'producto_id': otro, 'cantidad': 3}], self.eva)
        compras.fusionar_productos(otro, self.g)
        self.assertIsNone(self._fila())
        self.assertEqual(self._linea(self.eva)['estado'], 'pedido')

    def test_migracion_conserva_al_solicitante(self):
        self._pide(self.ana, 7)
        con = compras._conn()
        con.execute('DROP TABLE pedidos_personas')
        con.commit(); con.close()
        compras.init_db(); compras.init_db()
        self.assertEqual([(p['nombre'], p['cantidad']) for p in self._fila()['personas']], [('Ana', 7)])

    def test_borrar_a_quien_pidio_conserva_el_pedido(self):
        self._pide(self.ana, 7)
        compras.crear_usuario('adm', 'Adm', 'clave-larga-123', rol='admin')
        compras.eliminar_usuario(self.ana)
        self.assertEqual(self._fila()['cantidad_sugerida'], 7)


class TestRolPedidos(_Base):
    """El rol que solo pide: ni precios, ni proveedores ocultos, ni pedidos ajenos."""

    @classmethod
    def setUpClass(cls):
        os.environ['DENTIDESK_ENABLED'] = 'false'
        os.environ.pop('RENDER', None)
        import server
        cls.server, cls.app = server, server.app.test_client()

    def setUp(self):
        super().setUp()
        self.uid = {r: compras.crear_usuario(r, r, 'clave-larga-123', rol=r)
                    for r in ('pedidos', 'solicitante', 'inventario', 'lectura')}
        self.h = {r: {'X-Compras-Token': compras.crear_sesion(i)} for r, i in self.uid.items()}
        self.prov = compras.crear_proveedor('GAC')
        self.g = compras.crear_producto('Guantes M')
        compras.crear_compra({'fecha': '2026-07-01', 'proveedor_id': self.prov},
                             [{'producto_id': self.g, 'cantidad': 4, 'precio_unitario': 98765}])
        self.correos = []
        self._orig = self.server.notify._enviar_email_recepcion
        self.server.notify._enviar_email_recepcion = lambda a, h: self.correos.append((a, h))

    def tearDown(self):
        self.server.notify._enviar_email_recepcion = self._orig
        super().tearDown()

    def _get(self, ruta, rol='pedidos'):
        return self.app.get('/api/compras/' + ruta, headers=self.h[rol])

    def _post(self, ruta, body, rol='pedidos'):
        return self.app.post('/api/compras/' + ruta, headers=self.h[rol], json=body)

    def test_ve_la_ultima_compra_pero_no_el_precio(self):
        r = self._get('pedir/catalogo')
        self.assertNotIn('98765', r.get_data(as_text=True))
        u = r.get_json()['productos'][0]['ultima']
        self.assertEqual((u['proveedor'], u['cantidad'], u['fecha']), ('GAC', 4, '2026-07-01'))
        self.assertIn('98765', self._get('pedir/catalogo', 'solicitante').get_data(as_text=True))

    def test_proveedor_confidencial_no_sale_en_el_catalogo(self):
        compras.actualizar_proveedor(self.prov, confidencial=True)
        for rol in ('pedidos', 'inventario'):
            self.assertNotIn('GAC', self._get('pedir/catalogo', rol).get_data(as_text=True))

    def test_todo_lo_demas_esta_cerrado(self):
        for ruta in ('productos', 'compras', 'proveedores', 'categorias', 'solicitudes', 'pedidos',
                     'solicitudes/sugerencias', 'reportes', 'usuarios', f'productos/{self.g}'):
            with self.subTest(ruta=ruta):
                self.assertIn(self._get(ruta).status_code, (403, 404))
        for ruta in ('solicitudes', 'solicitudes/cancelar', 'pedidos/marcar', 'pedidos/asociar',
                     'pedidos/descartar', 'movimiento', 'salida', 'foto'):
            with self.subTest(ruta=ruta):
                self.assertEqual(self._post(ruta, {}).status_code, 403)
        self.assertEqual(self._get('pedir/catalogo', 'lectura').status_code, 403)

    def test_pide_y_ve_solo_lo_suyo(self):
        self.assertEqual(self._post('pedir', {'producto_id': self.g, 'cantidad': 3}).get_json()['n'], 1)
        self.assertEqual(len(self._get('pedir/mios').get_json()['pedidos']), 1)
        self.assertEqual(self._get('pedir/mios', 'solicitante').get_json()['pedidos'], [])
        self.assertEqual(self._post('pedir', {'producto_id': 9999, 'cantidad': 1}).status_code, 400)
        self.assertEqual(self._post('pedir', {'cantidad': 1}).status_code, 400)

    def test_solo_lo_urgente_manda_correo_y_va_escapado(self):
        self._post('pedir', {'producto_id': self.g, 'cantidad': 3})
        self.assertEqual(self.correos, [])
        self._post('pedir', {'producto_id': self.g, 'cantidad': 3, 'urgente': True, 'nota': '<b>ya'})
        self.assertEqual(len(self.correos), 1)
        self.assertIn('&lt;b&gt;ya', self.correos[0][1])

    def _area(self, nombre='Laboratorio'):
        uid = compras.crear_area_qr(nombre)
        return uid, {'X-Compras-Token': next(a['token'] for a in compras.listar_qr_pedir() if a['id'] == uid)}

    def test_qr_entra_directo_y_solo_puede_pedir(self):
        _, h = self._area()
        me = self.app.get('/api/compras/me', headers=h).get_json()['usuario']
        self.assertEqual((me['nombre'], me['caps']), ('Laboratorio', ['pedir']))
        r = self.app.post('/api/compras/pedir', headers=h, json={'producto_id': self.g, 'cantidad': 2})
        self.assertEqual(r.get_json()['n'], 1)
        for ruta in ('compras', 'productos', 'usuarios', 'qr-pedir', 'solicitudes'):
            with self.subTest(ruta=ruta):
                self.assertEqual(self.app.get('/api/compras/' + ruta, headers=h).status_code, 403)

    def test_qr_no_hereda_otro_rol_ni_tareas(self):
        uid, h = self._area()
        compras.actualizar_usuario(uid, rol_tareas='admin')
        self.assertEqual(self.app.get('/api/compras/me', headers=h).get_json()['usuario']['caps'], ['pedir'])
        compras.actualizar_usuario(uid, rol='admin')
        self.assertEqual(self.app.get('/api/compras/me', headers=h).status_code, 401)
        with self.assertRaises(ValueError):
            compras.renovar_qr(uid)

    def test_cambiar_el_qr_anula_el_impreso_y_salir_no(self):
        uid, h = self._area()
        self.app.post('/api/compras/logout', headers=h)
        self.assertEqual(self.app.get('/api/compras/me', headers=h).status_code, 200)
        compras.renovar_qr(uid)
        self.assertEqual(self.app.get('/api/compras/me', headers=h).status_code, 401)
        compras.actualizar_usuario(uid, activo=False)
        self.assertEqual(compras.listar_qr_pedir()[-1]['nombre'], 'pedidos')

    def test_solo_un_admin_crea_qr(self):
        self.assertEqual(self._post('qr-pedir', {'nombre': 'Aseo'}, 'inventario').status_code, 403)
        adm = {'X-Compras-Token': compras.crear_sesion(compras.crear_usuario('adm', 'Adm', 'clave-larga-123', rol='admin'))}
        r = self.app.post('/api/compras/qr-pedir', headers=adm, json={'nombre': 'Clínica'})
        self.assertTrue(r.get_json()['areas'][-1]['qr'].startswith('data:image/svg'))
        self.assertEqual(self.app.post('/api/compras/qr-pedir', headers=adm, json={'nombre': 'clinica'}).status_code, 400)

    def test_foto_la_ve_quien_pidio_y_quien_compra(self):
        r = self.app.post('/api/compras/pedir/libre', headers=self.h['pedidos'], data={
            'texto': 'Máscara', 'cantidad': '', 'foto': (io.BytesIO(b'imagen'), '../../x.jpg')})
        lid = r.get_json()['id']
        for rol, espera in (('pedidos', 200), ('inventario', 200)):
            resp = self._get(f'pedir/foto/{lid}', rol)
            self.assertEqual(resp.status_code, espera)
            resp.close()
        otro = compras.crear_sesion(compras.crear_usuario('otra', 'Otra', 'clave-larga-123', rol='pedidos'))
        self.assertEqual(self.app.get(f'/api/compras/pedir/foto/{lid}',
                                      headers={'X-Compras-Token': otro}).status_code, 404)

    def test_foto_que_no_es_imagen_se_rechaza(self):
        r = self.app.post('/api/compras/pedir/libre', headers=self.h['pedidos'], data={
            'texto': 'Máscara', 'foto': (io.BytesIO(b'<script>'), 'x.html')})
        self.assertEqual((r.status_code, pedidos.libres()), (400, []))


if __name__ == '__main__':
    unittest.main(verbosity=2)
