"""
test_pedidos.py - Del chat «Insumos» a un pedido listo para confirmar.

Cero red, cero correo. Base SQLite temporal (la de test_compras).

    cd admin && python test_pedidos.py

Lo que duele si falla: pedir dos veces lo mismo, mostrarle un proveedor confidencial a
quien no debe verlo, y que una medida («Niti 018») se lea como cantidad.
"""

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


if __name__ == '__main__':
    unittest.main(verbosity=2)
