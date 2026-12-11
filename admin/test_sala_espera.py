"""
test_sala_espera.py - La tele de la sala de espera: mensajes de la franja,
configuracion y latido del mini PC.

Cero red: todo en una carpeta temporal.

    cd admin && python test_sala_espera.py

Por que se prueba: la tele la mira cada paciente que espera. Un mensaje vencido
que sigue en pantalla ("Cerramos el 24") o un latido que acepta rutas raras son
errores que se ven en publico.
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix='sala_test_'))
os.environ['PATIENT_INDEX_PATH'] = str(_TMP / 'patient_index.json')
os.environ['SALA_ESPERA_PATH'] = str(_TMP / 'sala_espera.json')
os.environ['DENTIDESK_ENABLED'] = 'false'
sys.path.insert(0, str(Path(__file__).parent))

import sala_espera as sala   # noqa: E402

HOY = '2026-12-20'


def _reset():
    p = Path(os.environ['SALA_ESPERA_PATH'])
    if p.exists():
        p.unlink()


class TestMensajes(unittest.TestCase):
    def setUp(self):
        _reset()

    def test_arranca_con_mensajes_iniciales(self):
        d = sala.pantalla(HOY)
        self.assertEqual(len(d['mensajes']), len(sala.MENSAJES_INICIALES))

    def test_lista_vacia_es_decision_y_se_respeta(self):
        for m in sala.cargar()['mensajes']:
            sala.borrar_mensaje(m['id'])
        self.assertEqual(sala.pantalla(HOY)['mensajes'], [])
        self.assertEqual(sala.cargar()['mensajes'], [])   # no se vuelven a sembrar

    def test_fechas_inclusive(self):
        m = sala.guardar_mensaje('Cerramos el 24', desde='2026-12-22', hasta='2026-12-24')
        msg = next(x for x in sala.cargar()['mensajes'] if x['id'] == m['id'])
        self.assertFalse(sala.vigente(msg, '2026-12-21'))
        self.assertTrue(sala.vigente(msg, '2026-12-22'))
        self.assertTrue(sala.vigente(msg, '2026-12-24'))
        self.assertFalse(sala.vigente(msg, '2026-12-25'))
        self.assertEqual(sala.estado_mensaje(msg, '2026-12-21'), 'programado')
        self.assertEqual(sala.estado_mensaje(msg, '2026-12-25'), 'vencido')

    def test_apagado_no_sale(self):
        m = sala.guardar_mensaje('Hola', activo=False)
        self.assertNotIn('Hola', sala.pantalla(HOY)['mensajes'])
        sala.guardar_mensaje('Hola', activo=True, id_=m['id'])
        self.assertIn('Hola', sala.pantalla(HOY)['mensajes'])

    def test_validaciones(self):
        with self.assertRaises(sala.ErrorSala):
            sala.guardar_mensaje('   ')
        with self.assertRaises(sala.ErrorSala):
            sala.guardar_mensaje('x' * (sala.MAX_LARGO_MENSAJE + 1))
        with self.assertRaises(sala.ErrorSala):
            sala.guardar_mensaje('Hola', desde='24/12/2026')
        with self.assertRaises(sala.ErrorSala):
            sala.guardar_mensaje('Hola', desde='2026-12-24', hasta='2026-12-20')
        with self.assertRaises(sala.ErrorSala):
            sala.guardar_mensaje('Hola', id_='noexiste')

    def test_espacios_se_compactan(self):
        m = sala.guardar_mensaje('  Hola \n  mundo  ')
        self.assertEqual(m['texto'], 'Hola mundo')

    def test_mover(self):
        ids = [m['id'] for m in sala.cargar()['mensajes']]
        sala.mover_mensaje(ids[1], -1)
        nuevos = [m['id'] for m in sala.cargar()['mensajes']]
        self.assertEqual(nuevos[:2], [ids[1], ids[0]])
        sala.mover_mensaje(nuevos[0], -1)          # en el borde: no hace nada
        self.assertEqual([m['id'] for m in sala.cargar()['mensajes']], nuevos)


class TestConfig(unittest.TestCase):
    def setUp(self):
        _reset()

    def test_limites(self):
        cfg = sala.guardar_config({'cada_cuantos_humor': 99, 'segundos_mensaje': 1})
        self.assertEqual(cfg['cada_cuantos_humor'], 20)
        self.assertEqual(cfg['segundos_mensaje'], 5)

    def test_url_invalida(self):
        with self.assertRaises(sala.ErrorSala):
            sala.guardar_config({'url_resena': 'javascript:alert(1)'})

    def test_claves_desconocidas_se_ignoran(self):
        cfg = sala.guardar_config({'otra_cosa': 1, 'con_sonido': True})
        self.assertNotIn('otra_cosa', cfg)
        self.assertTrue(cfg['con_sonido'])

    def test_qr_apagado_no_se_manda(self):
        sala.guardar_config({'mostrar_qr_resena': False})
        self.assertEqual(sala.pantalla(HOY)['qr_resena'], '')


class TestLatido(unittest.TestCase):
    def setUp(self):
        _reset()

    def test_sanea_rutas(self):
        r = sala.registrar_latido({'videos': [
            {'ruta': 'Humor/clip 1.mp4', 'mb': 12.34},
            {'ruta': 'Educativos\\aao.mp4', 'mb': 'x'},
            {'ruta': '../secreto.mp4'},
            {'ruta': 'Otra/clip.mp4'},
            {'ruta': 'Humor/foto.jpg'},
            {'ruta': 'Humor/<script>.mp4'},
            'basura',
        ], 'reproduciendo': 'Humor/clip 1.mp4'})
        self.assertEqual(r['videos'], 2)
        tele = sala.admin(HOY)['tele']
        self.assertEqual([v['ruta'] for v in tele['videos']],
                         ['Humor/clip 1.mp4', 'Educativos/aao.mp4'])
        self.assertEqual(tele['reproduciendo'], 'Humor/clip 1.mp4')

    def test_latido_basura_no_revienta(self):
        self.assertEqual(sala.registrar_latido(None)['videos'], 0)
        self.assertEqual(sala.registrar_latido({'videos': 'x'})['videos'], 0)

    def test_pausar(self):
        sala.registrar_latido({'videos': [{'ruta': 'Humor/a.mp4'}]})
        sala.pausar_video('Humor/a.mp4', True)
        self.assertEqual(sala.pantalla(HOY)['pausados'], ['Humor/a.mp4'])
        self.assertTrue(sala.admin(HOY)['tele']['videos'][0]['pausado'])
        sala.pausar_video('Humor/a.mp4', False)
        self.assertEqual(sala.pantalla(HOY)['pausados'], [])
        with self.assertRaises(sala.ErrorSala):
            sala.pausar_video('../x.mp4')


class TestVimeo(unittest.TestCase):
    def setUp(self):
        _reset()

    def test_formatos_de_enlace(self):
        casos = {
            'https://vimeo.com/123456789': ('123456789', ''),
            'https://vimeo.com/123456789/abcdef1234': ('123456789', 'abcdef1234'),
            'https://player.vimeo.com/video/123456789?h=abcdef1234': ('123456789', 'abcdef1234'),
            # En un showcase el primer numero es la coleccion, no el video.
            'https://vimeo.com/showcase/1234567/video/987654321': ('987654321', ''),
            'https://vimeo.com/channels/staffpicks/22439234': ('22439234', ''),
        }
        for url, esperado in casos.items():
            with self.subTest(url=url):
                self.assertEqual(sala.leer_vimeo(url), esperado)

    def test_enlaces_que_no_son_de_vimeo(self):
        for url in ('https://youtube.com/watch?v=1', 'https://evilvimeo.com/123456789',
                    'javascript:alert(1)', '', 'https://vimeo.com/acerca'):
            with self.subTest(url=url), self.assertRaises(sala.ErrorSala):
                sala.leer_vimeo(url)

    def test_agregar_apagar_borrar(self):
        v = sala.agregar_vimeo('https://vimeo.com/123456789/abcdef1234', 'Higiene con brackets')
        self.assertEqual(sala.pantalla(HOY)['vimeo'],
                         [{'id': '123456789', 'hash': 'abcdef1234', 'titulo': 'Higiene con brackets'}])
        with self.assertRaises(sala.ErrorSala):
            sala.agregar_vimeo('https://player.vimeo.com/video/123456789')   # repetido
        sala.cambiar_vimeo(v['id'], activo=False)
        self.assertEqual(sala.pantalla(HOY)['vimeo'], [])
        sala.borrar_vimeo(v['id'])
        self.assertEqual(sala.admin(HOY)['vimeo'], [])

    def test_fallidos_se_informan_al_panel(self):
        sala.agregar_vimeo('https://vimeo.com/123456789')
        sala.registrar_latido({'vimeo_fallidos': ['123456789', 'basura'],
                               'reproduciendo': 'Vimeo/123456789'})
        d = sala.admin(HOY)
        self.assertTrue(d['vimeo'][0]['fallo'])
        self.assertEqual(d['tele']['vimeo_fallidos'], ['123456789'])
        self.assertEqual(d['tele']['reproduciendo'], 'Vimeo/123456789')


class TestRutas(unittest.TestCase):
    """Que las rutas del panel exijan el token y las de la tele no."""

    @classmethod
    def setUpClass(cls):
        os.environ['ADMIN_TOKEN'] = 'token-de-prueba'
        import server
        cls.c = server.app.test_client()

    def setUp(self):
        _reset()

    def test_admin_sin_token_403(self):
        self.assertEqual(self.c.get('/api/sala/admin').status_code, 403)
        self.assertEqual(self.c.post('/api/sala/mensaje', json={'texto': 'x'}).status_code, 403)

    def test_flujo_panel(self):
        h = {'X-Admin-Token': 'token-de-prueba'}
        r = self.c.post('/api/sala/mensaje', json={'texto': 'Nuevo'}, headers=h)
        self.assertTrue(r.get_json()['ok'])
        r = self.c.post('/api/sala/mensaje', json={'texto': ''}, headers=h)
        self.assertEqual(r.status_code, 400)
        self.assertIn('vacío', r.get_json()['error'])
        d = self.c.get('/api/sala/admin', headers=h).get_json()
        self.assertIn('Nuevo', [m['texto'] for m in d['mensajes']])

    def test_pantalla_publica(self):
        d = self.c.get('/api/sala/pantalla').get_json()
        self.assertTrue(d['ok'])
        self.assertIn('mensajes', d)


if __name__ == '__main__':
    unittest.main()
