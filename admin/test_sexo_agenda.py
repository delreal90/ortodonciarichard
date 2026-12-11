"""
test_sexo_agenda.py - El sexo del paciente NUEVO que agenda por el sitio.

DentiDesk le crea la ficha como "masculino" (createAgenda no recibe el sexo y
no hay endpoint para corregirla). El sistema adivina por el nombre y:
  - si dice hombre con seguridad, no hace nada;
  - si dice mujer, avisa a recepcion para cambiarlo a Femenino;
  - si no se sabe, avisa a recepcion para revisarlo.

Cero red y cero correo: DentiDesk, SMTP y los registros se interceptan.

    cd admin && python test_sexo_agenda.py
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_TMP = Path(tempfile.mkdtemp(prefix='sexo_agenda_test_'))
os.environ['PATIENT_INDEX_PATH'] = str(_TMP / 'patient_index.json')
os.environ['LINKS_AGENDA_PATH'] = str(_TMP / 'links_agenda.json')
os.environ['DENTIDESK_ENABLED'] = 'false'
os.environ.pop('RENDER', None)
os.environ.pop('RUN_PATIENT_SYNC', None)
sys.path.insert(0, str(Path(__file__).parent))

import genero      # noqa: E402

# RUTs sinteticos con DV valido (ningun RUT real en este repo publico).
RUT_NUEVO = '14.141.411-9'
RUT_CONOCIDO = '12.345.678-5'


def _base():
    return (
        [{'nombres': 'Catalina', 'genero': 'F'}] * 20 +
        [{'nombres': 'Ignacio', 'genero': 'M'}] * 20 +
        # 9 de 10: pasa el umbral del informe (85%) pero NO el de la agenda (95%)
        [{'nombres': 'Tomas', 'genero': 'M'}] * 9 +
        [{'nombres': 'Tomas', 'genero': 'F'}] * 1 +
        [{'nombres': 'Andrea', 'genero': 'F'}] * 5 +
        [{'nombres': 'Andrea', 'genero': 'M'}] * 4 +
        [{'nombres': 'Raro', 'genero': 'M'}] * 4
    )


class TestAccionAgenda(unittest.TestCase):
    def setUp(self):
        self.t = genero.construir_tabla(_base())

    def accion(self, nombre):
        return genero.accion_agenda(nombre, self.t)['accion']

    def test_hombre_seguro_no_avisa(self):
        self.assertEqual(self.accion('Ignacio Andres'), genero.ACCION_NADA)

    def test_mujer_avisa_cambiar_a_femenino(self):
        self.assertEqual(self.accion('Catalina'), genero.ACCION_FEMENINO)

    def test_nombre_repartido_avisa_revisar(self):
        self.assertEqual(self.accion('Andrea'), genero.ACCION_REVISAR)

    def test_desconocido_avisa_revisar(self):
        self.assertEqual(self.accion('Nombre Inexistente'), genero.ACCION_REVISAR)
        self.assertEqual(self.accion(''), genero.ACCION_REVISAR)

    def test_la_agenda_es_mas_exigente_que_el_informe(self):
        """'Tomas' 9 de 10: el informe lo sugiere hombre, pero la agenda NO se
        queda callada con un 90%: un error ahi deja a una paciente como hombre
        sin que nadie lo mire."""
        self.assertEqual(genero.inferir('Tomas', self.t)['sexo'], 'M')
        self.assertEqual(self.accion('Tomas'), genero.ACCION_REVISAR)

    def test_pocos_casos_no_alcanzan_para_callarse(self):
        """4 'Raro' hombres pasan el minimo del informe (3) pero no el de la
        agenda (5)."""
        self.assertEqual(genero.inferir('Raro', self.t)['sexo'], 'M')
        self.assertEqual(self.accion('Raro'), genero.ACCION_REVISAR)

    def test_el_umbral_del_informe_no_cambio(self):
        self.assertEqual(genero.UMBRAL, 0.85)
        self.assertEqual(genero.MIN_CASOS, 3)


class TestCorreo(unittest.TestCase):
    def setUp(self):
        import notify
        self.notify = notify
        self.enviados = []
        p = mock.patch.object(notify, '_enviar_email_recepcion',
                              lambda asunto, html: self.enviados.append((asunto, html)) or True)
        p.start()
        self.addCleanup(p.stop)
        self.datos = {'nombre': 'Catalina Pérez', 'rut_fmt': '14.141.411-9',
                      'fecha_legible': 'lunes 7 de enero', 'hora': '10:00',
                      'doctor_nombre': 'Dr. Prueba', 'motivo_label': 'Primera Consulta'}

    def test_femenino(self):
        self.notify.avisar_recepcion_sexo_paciente_nuevo(
            self.datos, 'femenino', {'casos': 20, 'confianza': 1.0})
        asunto, html = self.enviados[0]
        self.assertIn('Femenino', asunto)
        self.assertIn('Catalina', asunto)
        self.assertIn('Femenino', html)
        self.assertIn('20 pacientes', html)

    def test_revisar(self):
        self.notify.avisar_recepcion_sexo_paciente_nuevo(self.datos, 'revisar')
        asunto, html = self.enviados[0]
        self.assertIn('Revisar', asunto)
        self.assertIn('masculino', html)

    def test_nombre_escapado(self):
        d = dict(self.datos, nombre='<script>x</script>')
        self.notify.avisar_recepcion_sexo_paciente_nuevo(d, 'revisar')
        self.assertNotIn('<script>', self.enviados[0][1])


class TestReservar(unittest.TestCase):
    """El enganche en /api/agenda/reservar: solo al paciente NUEVO, solo con
    DentiDesk real, y un fallo del aviso no rompe la reserva."""

    @classmethod
    def setUpClass(cls):
        import server
        cls.server = server

    def setUp(self):
        server = self.server
        self.client = server.app.test_client()
        self.avisos = []
        self.indice = {}
        cfg_real = server.scheduling.load_config()

        def _cfg():
            c = dict(cfg_real)
            c['dentidesk'] = dict(cfg_real['dentidesk'], enabled=True)
            return c

        motivo = next(k for k, m in cfg_real['motivos'].items()
                      if isinstance(m, dict) and m.get('id_reason') and not m.get('compuesto')
                      and not m.get('solo_link'))
        self.body = {'doctor': next(k for k, d in cfg_real['doctores'].items() if isinstance(d, dict)), 'motivo': motivo,
                     'fecha': '2030-01-07', 'hora': '10:00',
                     'nombres': 'Catalina', 'apellidos': 'Prueba',
                     'email': 'demo@demo.cl', 'telefono': '+56900000000'}

        def _lookup(rut):
            return self.indice.get(server.scheduling.limpiar_rut(rut))

        parches = (
            (server.scheduling, 'load_config', _cfg),
            (__import__('pacientes'), 'lookup', _lookup),
            (__import__('pacientes'), 'accion_sexo_agenda',
             lambda n: genero.accion_agenda(n, genero.construir_tabla(_base()))),
            (server.dentidesk, 'disponibilidad_real', lambda *a, **k: ([], [])),
            (server.scheduling, 'horas_disponibles', lambda *a, **k: ['10:00']),
            (server.scheduling, 'dentro_de_ventana', lambda *a, **k: True),
            (server.scheduling, 'cumple_anticipacion', lambda *a, **k: True),
            (server.dentidesk, 'crear_cita', lambda **k: {'ok': True, 'id_cita': '1'}),
            (server, '_refrescar_dia_reservado', lambda *a, **k: None),
            (server, '_anotar_aceptacion', lambda *a, **k: None),
            (server.paciente_estado, 'registrar_reserva_online', lambda *a, **k: None),
            (__import__('confirmaciones'), 'marcar_enviada', lambda *a, **k: None),
            (__import__('stats'), 'registrar', lambda *a, **k: None),
            (server.notify, 'enviar_confirmacion', lambda *a, **k: {'ok': True}),
            (server.notify, 'enviar_aviso_agendamiento', lambda *a, **k: None),
            (server.notify, 'avisar_recepcion_sexo_paciente_nuevo',
             lambda datos, accion, sug=None: self.avisos.append((datos, accion))),
        )
        for obj, attr, val in parches:
            p = mock.patch.object(obj, attr, val)
            p.start()
            self.addCleanup(p.stop)

    def reservar(self, **extra):
        body = dict(self.body, rut=RUT_NUEVO)
        body.update(extra)
        r = self.client.post('/api/agenda/reservar', json=body)
        self.assertEqual(r.status_code, 200, r.get_json())
        return r

    def test_paciente_nueva_avisa_femenino(self):
        self.reservar()
        self.assertEqual(len(self.avisos), 1)
        datos, accion = self.avisos[0]
        self.assertEqual(accion, 'femenino')
        self.assertIn('Catalina', datos['nombre'])

    def test_paciente_nuevo_hombre_no_avisa(self):
        self.reservar(nombres='Ignacio')
        self.assertEqual(self.avisos, [])

    def test_nombre_dudoso_avisa_revisar(self):
        self.reservar(nombres='Andrea')
        self.assertEqual(self.avisos[0][1], 'revisar')

    def test_paciente_conocido_no_avisa(self):
        """Su ficha ya existe en DentiDesk con su sexo: no se toca."""
        import scheduling
        self.indice[scheduling.limpiar_rut(RUT_CONOCIDO)] = {
            'nombres': 'Catalina', 'apellidos': 'X', 'email': 'c@x.cl', 'genero': 'F'}
        self.reservar(rut=RUT_CONOCIDO)
        self.assertEqual(self.avisos, [])

    def test_un_fallo_del_aviso_no_rompe_la_reserva(self):
        def _revienta(*a, **k):
            raise RuntimeError('smtp caido')
        with mock.patch.object(self.server.notify, 'avisar_recepcion_sexo_paciente_nuevo', _revienta):
            r = self.reservar()
        self.assertTrue(r.get_json()['ok'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
