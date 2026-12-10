"""
test_casos.py — Pruebas del buscador de casos tratados. CERO RED.

Base SQLite temporal con citas sintéticas. 🔒 RUT y nombres INVENTADOS: el repo es
público.
"""

import os
import sys
import tempfile
import unittest
from datetime import date

_TMP = tempfile.mkdtemp(prefix='casos_test_')
os.environ['KPI_DB_PATH'] = os.path.join(_TMP, 'clinica_test.db')

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import basedatos   # noqa: E402
import kpi         # noqa: E402
import casos       # noqa: E402

HOY = date(2026, 12, 10)


def _c(fecha, motivo, doctor='alberto'):
    return {'fecha': fecha, 'motivo': motivo, 'doctor': doctor,
            'categoria': kpi.categoria_motivo(motivo)}


class TestTipoCita(unittest.TestCase):
    def test_diccionario(self):
        self.assertEqual(casos.tipo_cita('Instalar Carriere'), ('instalacion', 'distalizador'))
        self.assertEqual(casos.tipo_cita('Montaje Total'), ('instalacion', 'brackets'))
        self.assertEqual(casos.tipo_cita('Retiro Total')[0], 'retiro_total')
        self.assertEqual(casos.tipo_cita('Retiro Disyuntor')[0], 'retiro_fase')

    def test_retenedor_fijo_es_fin_no_inicio(self):
        # Para el embudo comercial es "inicio"; acá es la contención.
        self.assertEqual(kpi.categoria_motivo('Retenedor Fijo'), 'inicio_fijos')
        self.assertEqual(casos.tipo_cita('Retenedor Fijo')[0], 'contencion')

    def test_refinamiento_no_abre(self):
        self.assertEqual(casos.tipo_cita('Instalar Refinamiento Digitrack')[0], 'control')

    def test_tildes_y_mayusculas(self):
        self.assertEqual(casos.tipo_cita('IMPRESIÓN + BANDAS P / PÉNDULO'),
                         ('preparacion', 'distalizador'))


class TestArmado(unittest.TestCase):
    def test_tratamiento_completo(self):
        eps = casos.armar_episodios([
            _c('2023-03-01', 'Montaje Total'),
            _c('2023-04-01', 'Control Fijo'), _c('2023-05-01', 'Control Fijo'),
            _c('2023-05-15', 'Bracket Suelto'),
            _c('2023-12-01', 'Control Fijo'),
            _c('2024-05-01', 'Control Fijo'),
            _c('2024-09-01', 'Retiro Total'),
            _c('2024-10-01', 'Control Contención'),
        ], HOY)
        self.assertEqual(len(eps), 1)
        e = eps[0]
        self.assertEqual((e['inicio'], e['fin'], e['estado']),
                         ('2023-03-01', '2024-09-01', 'terminado'))
        self.assertEqual((e['n_controles'], e['n_urgencias']), (4, 1))
        self.assertEqual(e['fase'], 'unica')
        self.assertTrue(e['inicio_confiable'])

    def test_preparacion_adelanta_inicio(self):
        eps = casos.armar_episodios([
            _c('2024-01-10', 'Impresión + Bandas p / Péndulo'),
            _c('2024-02-01', 'Instalar Péndulo'),
            _c('2024-08-01', 'Retiro Péndulo'),
        ], HOY)
        self.assertEqual(eps[0]['inicio'], '2024-01-10')
        self.assertEqual(eps[0]['estado'], 'fase_terminada')
        self.assertEqual(eps[0]['familias'], ['distalizador'])

    def test_segunda_fase(self):
        eps = casos.armar_episodios([
            _c('2022-03-01', 'Disyuntor'),
            _c('2022-09-01', 'Retiro Disyuntor'),
            _c('2024-03-01', 'Montaje Total'),
            _c('2025-06-01', 'Retiro Total'),
        ], HOY)
        self.assertEqual([e['fase'] for e in eps], ['fase_1', 'fase_2'])

    def test_retiro_de_fase_no_cierra_con_brackets(self):
        eps = casos.armar_episodios([
            _c('2023-01-01', 'Instalar Carriere'),
            _c('2023-06-01', 'Montaje Total'),
            _c('2023-07-01', 'Retiro Parcial'),
            _c('2023-12-01', 'Control Fijo'),
            _c('2024-06-01', 'Retiro Total'),
        ], HOY)
        self.assertEqual(len(eps), 1)
        self.assertEqual(eps[0]['familias'], ['distalizador', 'brackets'])
        self.assertEqual(eps[0]['fin'], '2024-06-01')

    def test_pausa_larga_cierra_sin_cierre(self):
        eps = casos.armar_episodios([
            _c('2022-01-10', 'Montaje Total'),
            _c('2022-02-10', 'Control Fijo'),
            _c('2024-01-10', 'Control Fijo'),
        ], HOY)
        self.assertEqual(eps[0]['estado'], 'sin_cierre')
        self.assertEqual(eps[0]['fin'], '2022-02-10')

    def test_en_curso(self):
        eps = casos.armar_episodios([_c('2026-09-01', 'Instalar Digitrack')], HOY)
        self.assertEqual(eps[0]['estado'], 'en_curso')
        self.assertIsNone(eps[0]['fin'])

    def test_venia_en_tratamiento_antes_de_la_base(self):
        # Controles sin instalación previa: ya estaba en tratamiento. El primer
        # "inicio" que se ve no es su inicio real y no entra a los promedios.
        eps = casos.armar_episodios([
            _c('2021-01-10', 'Control Fijo'), _c('2021-02-10', 'Control Fijo'),
            _c('2021-03-10', 'Montaje Parcial'),
            _c('2022-03-10', 'Retiro Total'),
        ], HOY)
        self.assertFalse(eps[0]['inicio_confiable'])

    def test_placa_tras_retiro_es_contencion(self):
        eps = casos.armar_episodios([
            _c('2023-01-01', 'Montaje Total'),
            _c('2023-07-01', 'Control Fijo'),
            _c('2024-01-01', 'Retiro Total'),
            _c('2024-02-01', 'Placa'),
        ], HOY)
        self.assertEqual(len(eps), 1)

    def test_accesorio_solo_no_abre(self):
        self.assertEqual(casos.armar_episodios(
            [_c('2024-01-01', 'Instalar Microtornillos')], HOY), [])


class TestProyeccionYBusqueda(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        kpi.init_db()
        con = basedatos.conectar()
        con.execute("CREATE TABLE IF NOT EXISTS pacientes (rut TEXT PRIMARY KEY, "
                    "nombres TEXT, apellidos TEXT, sexo TEXT, fecha_nacimiento TEXT)")
        filas = []
        n = 0

        def cita(rut, fecha, motivo, doctor='alberto', estado='atendido'):
            nonlocal n
            n += 1
            filas.append((str(n), fecha, '10:00', 30, doctor, motivo,
                          kpi.categoria_motivo(motivo), estado, rut))
        # Seis pacientes de Carriere con el Dr. Alberto, de 12 años al inicio.
        for i in range(6):
            rut = '9000000%d' % i
            con.execute('INSERT INTO pacientes VALUES (?,?,?,?,?)',
                        (rut, 'Paciente%d' % i, 'Inventado', 'F', '2011-06-01'))
            cita(rut, '2023-0%d-01' % (i + 1), 'Instalar Carriere')
            cita(rut, '2023-0%d-15' % (i + 1), 'Control Fijo')
            cita(rut, '2023-%02d-15' % (i + 7), 'Control Fijo')
            cita(rut, '2024-0%d-01' % (i + 1), 'Retiro Total')
        # Uno del Dr. Rodrigo y una cita cancelada que no debe contar.
        cita('80000001', '2023-02-01', 'Montaje Total', doctor='rodrigo')
        cita('80000001', '2023-03-01', 'Retiro Total', doctor='rodrigo', estado='cancelada')
        # Una cita del Dr. Vial no arma episodios.
        cita('70000001', '2023-02-01', 'Montaje Total', doctor='patricio')
        con.executemany('INSERT INTO citas (id_agenda, fecha, hora, duracion, doctor, motivo, '
                        'categoria, estado_norm, rut) VALUES (?,?,?,?,?,?,?,?,?)', filas)
        con.commit()
        con.close()
        casos.proyectar(hoy=HOY)

    def test_busqueda_carriere(self):
        r = casos.buscar({'doctor': 'alberto', 'familias': ['distalizador'],
                          'edad_min': 10, 'edad_max': 15})
        self.assertEqual(r['total'], 6)
        self.assertEqual(r['resumen']['n_duracion'], 6)
        self.assertEqual(r['resumen']['meses_mediana'], 12.0)
        self.assertEqual(sorted(e['edad_inicio'] for e in r['episodios']),
                         [11, 11, 11, 11, 11, 12])

    def test_edad_a_la_fecha_del_inicio(self):
        r = casos.buscar({'familias': ['distalizador'], 'edad_min': 12})
        # Nacidos en jun-2011: tienen 11 al instalar en 2023 antes de junio y 12 desde junio.
        self.assertEqual(r['total'], 1)

    def test_cancelada_no_cierra(self):
        r = casos.buscar({'doctor': 'rodrigo'})
        self.assertEqual(r['total'], 1)
        self.assertNotEqual(r['episodios'][0]['estado'], 'terminado')

    def test_vial_no_cuenta(self):
        self.assertEqual(casos.buscar({'doctor': 'patricio'})['total'], 0)

    def test_sin_estadistica_bajo_minimo(self):
        r = casos.buscar({'doctor': 'rodrigo'})
        self.assertNotIn('meses_mediana', r['resumen'])

    def test_linea_tiempo(self):
        t = casos.linea_tiempo('90000000')
        self.assertTrue(t['ok'])
        self.assertEqual(len(t['citas']), 4)
        self.assertEqual(t['episodios'][0]['aparatos'][0]['familia'], 'distalizador')

    def test_reproyectar_es_idempotente(self):
        a = casos.proyectar(hoy=HOY)
        b = casos.proyectar(hoy=HOY)
        self.assertEqual(a, b)


if __name__ == '__main__':
    unittest.main(verbosity=2)
