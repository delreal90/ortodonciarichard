"""
test_todo.py - Corre TODAS las pruebas del proyecto de una vez.

    cd admin && python test_todo.py

Cero red, cero correo, cero WhatsApp, cero DentiDesk: cada suite intercepta lo
que corresponda y escribe en archivos temporales. Se puede correr en cualquier
momento, incluso con el backend de produccion andando.

Cada archivo se ejecuta en un PROCESO APARTE a proposito: las suites fijan sus
variables de entorno (PATIENT_INDEX_PATH, COMPRAS_DB_PATH, ...) ANTES de
importar los modulos, asi que compartir intérprete las haria pisarse entre si.
"""

import sys
import subprocess
from pathlib import Path

SUITES = [
    ('fechas',      'test_fechas.py',      'hora de Chile vs. el reloj UTC de Render'),
    ('jsonstore',   'test_jsonstore.py',   'el guardado de datos que usan todos'),
    ('seguridad',   'test_seguridad.py',   'endpoints cerrados y saneo de subidas'),
    ('stats',       'test_stats.py',       'el registro de reservas no pierde datos'),
    ('cumpleanos',  'test_cumpleanos.py',  'importacion de fechas de nacimiento'),
    ('webhook_wa',  'test_webhook_wa.py',  'el webhook que cancela citas reales'),
    ('avisos',      'test_avisos.py',      'guardas de recaptacion / control dental / NPS'),
    ('consentimientos', 'test_consentimientos.py', 'no duplicar consentimientos + aviso del dia'),
    ('compras',     'test_compras.py',     'recurrentes, stock y migraciones'),
    ('pedidos',     'test_pedidos.py',     'del chat de insumos al pedido listo: no pedir dos veces, medidas vs. cantidades'),
    ('etiquetas',   'test_etiquetas.py',   'hojas de stickers: nunca imprimir sobre uno usado'),
    ('dolar',       'test_dolar.py',       'dolar observado en compras USD: fin de semana y API caida'),
    ('fichas',      'test_fichas.py',      'ficha primera consulta (Google Form) -> base'),
    ('seguimiento_pc', 'test_seguimiento_pc.py', 'seguimiento de primeras consultas que no avanzaron'),
    ('reactivacion', 'test_reactivacion.py', 'reactivacion de inactivos (terminados / abandonados)'),
    ('reporte_semanal', 'test_reporte_semanal.py', 'reporte semanal de KPIs de negocio'),
    ('backup',      'test_backup.py',      'respaldo de datos a Google Drive'),
    ('memoria',     'test_memoria.py',     'higiene de memoria (tope de 512 MB en Render)'),
    ('paciente_estado', 'test_paciente_estado.py', 'en que esta el paciente -> menu de motivos filtrado'),
    ('link_agenda', 'test_link_agenda.py', 'links de agenda pre-cargados desde el F2'),
    ('paciente_estado_api', 'test_paciente_estado_api.py', 'endpoints del menu filtrado (agenda + F2)'),
    ('link_agenda_api', 'test_link_agenda_api.py', 'endpoints del link pre-cargado (F2 + paciente)'),
    ('reagenda_diag', 'test_reagenda_diagnostico.py', 'el link de reagendar: motivo/doctor y por que falla'),
    ('reagenda_pend', 'test_reagenda_pendientes.py', 'el aviso a recepcion espera y no sale si ya agendo'),
    ('seguros',     'test_seguros.py',     'el prellenado nuevo: copia la glosa / agrupa por patron / renombre por aseguradora'),
    ('link_aseguradora', 'test_link_aseguradora.py', 'link para que el paciente actualice su aseguradora'),
    ('seguros_api',  'test_seguros_api.py',  'el interruptor central del auto-envio (panel, no cada F2)'),
    ('psq',          'test_psq.py',          'cuestionario de sueño: puntaje, corte y destinatario (doctor/recepcion)'),
    ('transversal',  'test_transversal.py',  'percentiles de Bishara: curva continua, sin inventar fuera de rango'),
    ('stopbang',     'test_stopbang.py',     'STOP-BANG: umbrales y el puntaje incompleto es un piso'),
    ('fairest',      'test_fairest.py',      'FAIREST 6/6+4: el item 6 con el P15 y las frases prohibidas'),
    ('informe_pc',   'test_informe_pc.py',   'informe de evaluacion: documento, seguimiento, oclusion y limites'),
    ('informe_pc_api','test_informe_pc_api.py','buscar informes de cualquier dia y los previos de un paciente'),
    ('tamizaje_link','test_tamizaje_link.py','QR del cuestionario de sueno: token, que instrumento toca y el borrador'),
    ('genero',       'test_genero.py',       'regla nombre->sexo aprendida de la base: Maria Jose vs Jose Maria'),
    ('sexo_agenda',  'test_sexo_agenda.py',  'paciente nuevo de la agenda online: aviso a recepcion si es mujer o no se sabe'),
    ('fotos_finales','test_fotos_finales.py','aviso de collage: el control post-retiro, no la urgencia'),
    ('kpi',          'test_kpi.py',          'datamart de KPIs: destino de la primera consulta, fugas y ocupacion'),
    ('basedatos',    'test_basedatos.py',    'el archivo de la base: el renombre a clinica.db no pierde datos'),
    ('clinico',      'test_clinico.py',      'proyeccion clinica: percentiles, clases por lado y el contador de muestra'),
    ('perfil',       'test_perfil.py',       'perfil de pacientes: referidos sin adivinar, geocodificacion sin RUT, tasas solo de cohortes cerradas'),
    ('loops',        'test_loops.py',        'los hilos del scheduler: ninguna variable se lee antes de existir'),
    ('fotos_api',    'test_fotos_api.py',    'observador de fotos de DIGITAL1: agenda del dia y aviso por correo'),
    ('carpetas',     'test_carpetas.py',     'carpeta de fotos del paciente: la inicial suelta no es un comodin'),
    ('llamadas',     'test_llamadas.py',     'llamadas de WhatsApp que nadie puede contestar: rechazar, responder, avisar'),
    ('tareas',       'test_tareas.py',       'bolsa de tareas: nunca proponer mas de lo que cabe ni que dos tomen la misma'),
    ('mensajes_libres', 'test_mensajes_libres.py', 'mensajes escritos al WhatsApp: aviso a recepcion sin inundar, auto-respuesta fuera de horario'),
    ('respaldos',    'test_vigilante_respaldos.py', 'vigilante de respaldos: avisa a los 4 dias, no todos los dias'),
    ('bajas',        'test_bajas.py',        'darse de baja: lista general, enlace del correo, BAJA por WhatsApp y evidencia de aceptacion'),
    ('casos',       'test_casos.py',        'buscador de casos tratados: tratamientos armados desde la agenda, duraciones honestas'),
    ('estudios',    'test_estudios.py',     'estudios de ortodoncia de DentiDesk: OC --- RC, el texto cuando la lista esta vacia'),
    ('sala_espera', 'test_sala_espera.py',  'tele de la sala de espera: mensajes con fechas, configuracion y latido saneado'),
    ('rendimiento', 'test_rendimiento_agenda.py', 'agenda online: citas-futuras con cache, /api/salud, lentas y marcas de KPIs'),
]

AQUI = Path(__file__).parent


def main():
    fallaron, total = [], 0
    for nombre, archivo, descripcion in SUITES:
        r = subprocess.run([sys.executable, archivo], cwd=str(AQUI),
                           capture_output=True, text=True)
        salida = (r.stdout or '') + (r.stderr or '')
        corridas = 0
        for linea in salida.splitlines():
            if linea.startswith('Ran ') and ' test' in linea:
                try:
                    corridas = int(linea.split()[1])
                except (ValueError, IndexError):
                    pass
        total += corridas
        if r.returncode == 0:
            print(f'  OK    {nombre:<12} {corridas:>3} pruebas  — {descripcion}')
        else:
            fallaron.append((nombre, salida))
            print(f'  FALLA {nombre:<12} {corridas:>3} pruebas  — {descripcion}')

    print('-' * 72)
    if fallaron:
        for nombre, salida in fallaron:
            print(f'\n===== detalle de {nombre} =====\n{salida}')
        print(f'{len(fallaron)} suite(s) con fallas, {total} pruebas corridas')
        return 1
    print(f'TODO OK — {total} pruebas en {len(SUITES)} suites')
    return 0


if __name__ == '__main__':
    sys.exit(main())
