"""
test_estudios.py — Estudios de ortodoncia leídos de DentiDesk. CERO RED.

🔒 RUT, ids y textos INVENTADOS (el repo es público). Los campos copian la FORMA de
la respuesta real de ajaxFichaEspecial.php (claves en mayúsculas, códigos como
texto, "I --- II 1/2" para OC --- RC).
"""

import os
import sys
import tempfile
import unittest
from datetime import date
from unittest import mock

_TMP = tempfile.mkdtemp(prefix='estudios_test_')
os.environ['KPI_DB_PATH'] = os.path.join(_TMP, 'clinica_test.db')

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import basedatos   # noqa: E402
import kpi         # noqa: E402
import casos       # noqa: E402
import estudios    # noqa: E402

HOY = date(2026, 12, 10)


def _estudio(ido, fm, fecha, **extra):
    c = {'ID_ORTODONCIA': str(ido), 'ID_FICHA_MEDICA': str(fm), 'ID_USUARIO': '1',
         'STATUS': '1', 'FECHA_CREACION_ORTODONCIA': fecha + ' 10:00:00',
         'FECHA_ACTUALIZACION_ORTODONCIA': fecha + ' 11:00:00',
         'DIAG_ESQUELETAL': '0', 'DIAG_FACIAL': '0', 'EXTRAORAL_CARA': '0'}
    c.update(extra)
    return c


class TestClases(unittest.TestCase):
    def test_oc_rc(self):
        oc, rc = estudios.oc_rc('I --- II 1/2')
        self.assertEqual((oc['clase'], rc['clase'], rc['cuartos']), ('I', 'II', 2))

    def test_cuartos(self):
        self.assertEqual(estudios.clase('II 1/4')['cuartos'], 1)
        self.assertEqual(estudios.clase('II 3/4')['cuartos'], 3)
        self.assertEqual(estudios.clase('III')['cuartos'], 4)
        self.assertEqual(estudios.clase('Clase I')['cuartos'], 0)
        self.assertIsNone(estudios.clase(''))
        self.assertIsNone(estudios.clase('sin dato'))

    def test_manda_la_rc(self):
        d = estudios.interpretar({'MOLAR_DERECHA_ANGLE': 'I --- II 1/2',
                                  'MOLAR_IZQUIERDA_ANGLE': 'I'})
        self.assertEqual((d['molar_der'], d['molar_izq'], d['clases_origen']),
                         ('II', 'I', 'lista'))


class TestInterpretar(unittest.TestCase):
    def test_lista(self):
        d = estudios.interpretar({'DIAG_ESQUELETAL': '3', 'DIAG_FACIAL': '3'})
        self.assertEqual((d['esqueletal'], d['esqueletal_det'], d['esqueletal_origen']),
                         ('II', 'Tipo II Maxilar', 'lista'))
        self.assertEqual((d['biotipo'], d['biotipo_origen']), ('dolicofacial', 'lista'))

    def test_texto_cuando_la_lista_esta_vacia(self):
        d = estudios.interpretar({
            'DIAG_ESQUELETAL': '0', 'DIAG_FACIAL': '0',
            'RESUMEN_DIAGNOSTICO': 'Clase III esquelétal\nBraquifacial\nClase molar: III\n'
                                   'Clase canina: II 1/4'})
        self.assertEqual((d['esqueletal'], d['esqueletal_origen']), ('III', 'texto'))
        self.assertEqual((d['biotipo'], d['biotipo_origen']), ('braquifacial', 'texto'))
        self.assertEqual((d['molar_der'], d['molar_izq'], d['canina_der']), ('III', 'III', 'II'))
        self.assertEqual(d['clases_origen'], 'texto')

    def test_sin_nada_queda_vacio(self):
        d = estudios.interpretar({'RESUMEN_DIAGNOSTICO': 'Apiñamiento leve'})
        self.assertEqual((d['esqueletal'], d['biotipo'], d['molar_der']), ('', '', ''))

    def test_texto_busqueda_sin_tildes(self):
        d = estudios.interpretar({'RESUMEN_PLAN_TRATAMIENTO': 'Distalización con Carriere'})
        self.assertIn('distalizacion con carriere', d['texto'])

    def test_numeros(self):
        d = estudios.interpretar({'SAGITAL_OJ': '5,5', 'VERTICAL_OB': '3', 'ANB_VALOR_T1': 'x'})
        self.assertEqual((d['resalte'], d['sobremordida'], d['anb']), (5.5, 3.0, None))


class TestLote(unittest.TestCase):
    def setUp(self):
        con = basedatos.conectar()
        con.execute('DROP TABLE IF EXISTS estudios_orto')
        con.execute('DROP TABLE IF EXISTS estudios_pacientes')
        con.commit()
        con.close()

    def test_guarda_y_reemplaza(self):
        r = estudios.recibir_lote([{'rut': '11.111.111-1', 'id_paciente': '501',
                                    'id_ficha_medica': '901',
                                    'estudios': [_estudio(1, 901, '2024-03-01'),
                                                 _estudio(2, 901, '2025-03-01')]}])
        self.assertEqual((r['pacientes'], r['estudios'], r['rechazados']), (1, 2, 0))
        # La lista que llega es completa: el estudio 2 ya no existe en DentiDesk.
        estudios.recibir_lote([{'rut': '111111111', 'id_paciente': '501',
                                'id_ficha_medica': '901',
                                'estudios': [_estudio(1, 901, '2024-03-01')]}])
        self.assertEqual([e['id'] for e in estudios.de_paciente('111111111')], ['1'])

    def test_rechaza_estudio_de_otra_ficha(self):
        r = estudios.recibir_lote([{'rut': '111111111', 'id_paciente': '501',
                                    'id_ficha_medica': '901',
                                    'estudios': [_estudio(3, 999, '2024-03-01')]}])
        self.assertEqual((r['estudios'], r['rechazados']), (0, 1))

    def test_rechaza_paciente_invalido(self):
        r = estudios.recibir_lote([{'rut': '', 'id_paciente': 'x', 'estudios': []}])
        self.assertEqual((r['pacientes'], r['rechazados']), (0, 1))

    def test_paciente_sin_ficha_queda_revisado(self):
        estudios.recibir_lote([{'rut': '222222222', 'id_paciente': '502',
                                'id_ficha_medica': '', 'estudios': []}])
        self.assertEqual(estudios.estado()['pacientes_revisados'], 1)

    def test_tope_del_lote(self):
        lote = [{'rut': '3%08d' % i, 'id_paciente': str(600 + i), 'id_ficha_medica': '',
                 'estudios': []} for i in range(estudios.LOTE_MAX + 10)]
        self.assertEqual(estudios.recibir_lote(lote)['pacientes'], estudios.LOTE_MAX)


class TestPendientesYBuscador(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        kpi.init_db()
        con = basedatos.conectar()
        con.execute('DELETE FROM citas')
        filas = []
        for i, (rut, f) in enumerate([('400000001', '2024-02-01'), ('400000002', '2025-06-01'),
                                      ('400000003', '2023-01-10')]):
            filas.append((str(9000 + i), f, '10:00', 60, 'alberto', 'Montaje Total',
                          'inicio_fijos', 'atendido', rut))
            filas.append((str(9100 + i), '2024-12-01' if i == 0 else '2026-01-10', '10:00', 30,
                          'alberto', 'Retiro Total', 'fin_definitivo', 'atendido', rut))
        filas.append(('9200', '2024-01-01', '10:00', 30, 'patricio', 'Montaje Total',
                      'inicio_fijos', 'atendido', '400000009'))
        con.executemany('INSERT INTO citas (id_agenda, fecha, hora, duracion, doctor, motivo, '
                        'categoria, estado_norm, rut) VALUES (?,?,?,?,?,?,?,?,?)', filas)
        con.commit()
        con.close()
        cls.idx = {'400000001': {'id_paciente': '701'}, '400000002': {'id_paciente': '702'},
                   '400000003': {}, '400000009': {'id_paciente': '709'}}

    def _pend(self, **kw):
        with mock.patch('pacientes._load_index', return_value=self.idx):
            return estudios.pendientes(hoy=HOY, **kw)

    def test_pendientes_solo_ortodoncia_con_id(self):
        con = basedatos.conectar()
        con.execute('DROP TABLE IF EXISTS estudios_pacientes')
        con.execute('DROP TABLE IF EXISTS estudios_orto')
        con.commit(); con.close()
        p = self._pend(limite=10)
        # Sin id de paciente (…003) y el del Dr. Vial (…009) no se piden.
        self.assertEqual([x['rut'] for x in p['pendientes']], ['400000002', '400000001'])
        estudios.recibir_lote([{'rut': '400000002', 'id_paciente': '702',
                                'id_ficha_medica': '802', 'estudios': []}])
        self.assertEqual([x['rut'] for x in self._pend(limite=10)['pendientes']], ['400000001'])

    def test_buscador_une_el_estudio(self):
        con = basedatos.conectar()
        con.execute('DROP TABLE IF EXISTS estudios_orto')
        con.commit(); con.close()
        estudios.recibir_lote([{'rut': '400000001', 'id_paciente': '701', 'id_ficha_medica': '801',
                                'estudios': [_estudio(11, 801, '2024-01-15', DIAG_ESQUELETAL='2',
                                    MOLAR_DERECHA_ANGLE='I --- II 1/2',
                                    MOLAR_IZQUIERDA_ANGLE='II 1/2',
                                    RESUMEN_PLAN_TRATAMIENTO='Distalizar con Carriere')]}])
        casos.proyectar(hoy=HOY)
        r = casos.buscar({'esqueletal': 'II'})
        self.assertEqual([e['rut'] for e in r['episodios']], ['400000001'])
        self.assertEqual(r['resumen']['con_estudio'], 1)
        self.assertEqual(casos.buscar({'clase_molar': 'II'})['total'], 1)
        self.assertEqual(casos.buscar({'texto': 'carriere'})['total'], 1)
        self.assertEqual(casos.buscar({'texto': 'extracciones'})['total'], 0)
        t = casos.linea_tiempo('400000001')
        self.assertEqual(t['estudios'][0]['plan'], 'Distalizar con Carriere')

    def test_estudio_muy_posterior_no_se_une(self):
        self.assertEqual(casos._estudio_de([{'id': '1', 'fecha': '2025-01-01', 'esqueletal': 'I',
                                             'biotipo': '', 'molar_der': '', 'molar_izq': '',
                                             'canina_der': '', 'canina_izq': '', 'anb': None}],
                                           '2024-01-01')[0], '')


if __name__ == '__main__':
    unittest.main(verbosity=2)
