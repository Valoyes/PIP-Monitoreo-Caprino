import re
import os
import io
import csv
import hashlib
import math
import hmac
import secrets
import struct
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from collections import Counter
from contextlib import contextmanager
from threading import RLock

import requests

from flask import (
    Flask,
    request,
    jsonify,
    Response,
    render_template_string,
    session,
    redirect,
    url_for
)

from sqlalchemy import create_engine, text


# ============================================================
# CONFIGURACION GENERAL
# ============================================================

app = Flask(__name__)

SUPABASE_URL = os.getenv("SUPABASE_URL", "").rstrip("/")
SUPABASE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")
IMPORT_TOKEN = os.getenv("IMPORT_TOKEN", "")

ADMIN_USER = os.getenv("ADMIN_USER", "")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")
FLASK_SECRET_KEY = os.getenv("FLASK_SECRET_KEY", "")

DISPOSITIVO = "TBEAM_001"
MIN_VENTANAS_RECUPERACION = 75  # 50 % inclusive de 150 ventanas

ZONA = ZoneInfo("America/Argentina/Buenos_Aires")

# Credenciales de mapas de uso público en navegador. En Render, limitar
# los dominios autorizados de estas claves a la URL de la aplicación.
MAPBOX_PUBLIC_TOKEN = os.getenv("MAPBOX_PUBLIC_TOKEN", "").strip()
GOOGLE_MAPS_API_KEY = os.getenv("GOOGLE_MAPS_API_KEY", "").strip()

LOGO_UNCO = (
    "https://extension.uncoma.edu.ar/wp-content/uploads/"
    "2020/09/Universidad-Nacional-del-Comahue-OFICIAL-"
    "Blanco-e1540911359350-298x300.png"
)

LOGO_BOCA = (
    "https://upload.wikimedia.org/wikipedia/commons/"
    "thumb/4/41/CABJ70.png/120px-CABJ70.png"
)

if not FLASK_SECRET_KEY:
    raise RuntimeError("Falta FLASK_SECRET_KEY")

app.secret_key = FLASK_SECRET_KEY

app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SECURE=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
    MAX_CONTENT_LENGTH=10 * 1024 * 1024
)

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "sqlite:///monitoreo.db"
)

if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace(
        "postgres://",
        "postgresql://",
        1
    )

if DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = DATABASE_URL.replace(
        "postgresql://",
        "postgresql+psycopg2://",
        1
    )

engine = create_engine(
    DATABASE_URL,
    pool_pre_ping=True
)

NOMBRES = [
    "Quieto",
    "Alimentándose",
    "Caminando",
    "Movimiento rápido",
    "No identificado",
    "Condición confusa"
]

CARACTERISTICAS = [
    "Media_Amag",
    "Std_Amag",
    "RMS_Amag",
    "Rango_P95_P5_Amag",
    "P5_Amag",
    "P95_Amag",
    "Media_Gmag",
    "Std_Gmag",
    "RMS_Gmag",
    "Rango_P95_P5_Gmag",
    "P5_Gmag",
    "P95_Gmag",
    "Velocidad_Pseudo",
    "Frecuencia_Dominante_Amag",
    "Energia_Espectral_Amag",
    "Frecuencia_Dominante_Gmag",
    "Energia_Espectral_Gmag",
    "Entropia_Espectral_Amag",
    "Concentracion_Pico_Amag"
]

# ============================================================
# FUNCIONES SUPABASE
# ============================================================

def verificar_supabase():

    if not SUPABASE_URL or not SUPABASE_KEY:
        raise RuntimeError("Supabase no configurado")


def headers_supabase(escritura=False):

    headers = {
        "apikey": SUPABASE_KEY,
        "Accept": "application/json"
    }

    if not SUPABASE_KEY.startswith("sb_secret_"):
        headers["Authorization"] = (
            "Bearer " + SUPABASE_KEY
        )

    if escritura:
        headers["Content-Type"] = "application/json"
        headers["Prefer"] = "return=representation"

    return headers


def supabase_get(tabla, params=None):

    verificar_supabase()

    respuesta = requests.get(
        f"{SUPABASE_URL}/rest/v1/{tabla}",
        headers=headers_supabase(),
        params=params or {},
        timeout=30
    )

    respuesta.raise_for_status()

    return respuesta.json()


def supabase_post(tabla, datos):

    verificar_supabase()

    respuesta = requests.post(
        f"{SUPABASE_URL}/rest/v1/{tabla}",
        headers=headers_supabase(escritura=True),
        json=datos,
        timeout=30
    )

    if not respuesta.ok:
        app.logger.error(
            "SUPABASE ERROR %s en %s: %s",
            respuesta.status_code,
            tabla,
            respuesta.text
        )

    respuesta.raise_for_status()

    return respuesta.json()


def supabase_delete(tabla, filtros):
    """Elimina filas de Supabase mediante filtros PostgREST."""
    verificar_supabase()
    respuesta = requests.delete(
        f"{SUPABASE_URL}/rest/v1/{tabla}",
        headers={**headers_supabase(escritura=True), "Prefer": "return=representation"},
        params=filtros,
        timeout=30
    )
    if not respuesta.ok:
        app.logger.error("SUPABASE DELETE %s %s: %s", tabla, respuesta.status_code, respuesta.text)
    respuesta.raise_for_status()
    return respuesta.json()


def supabase_patch(tabla, filtros, datos):

    verificar_supabase()

    respuesta = requests.patch(
        f"{SUPABASE_URL}/rest/v1/{tabla}",
        headers=headers_supabase(escritura=True),
        params=filtros,
        json=datos,
        timeout=30
    )

    respuesta.raise_for_status()

    return respuesta.json()


def consultar_dispositivo():

    registros = supabase_get(
        "dispositivos",
        {
            "select": "*",
            "identificador": f"eq.{DISPOSITIVO}",
            "limit": 1
        }
    )

    return registros[0] if registros else None


def consultar_comandos(dispositivo_id, limite=30):

    return supabase_get(
        "comandos",
        {
            "select": "*",
            "dispositivo_id": f"eq.{dispositivo_id}",
            "order": "id.desc",
            "limit": limite
        }
    )


# ============================================================
# FECHAS
# ============================================================

def fecha_utc():

    return datetime.now(timezone.utc).isoformat()


def interpretar_fecha(valor):

    if not valor:
        return None

    try:

        fecha = datetime.fromisoformat(
            str(valor).replace("Z", "+00:00")
        )

        if fecha.tzinfo is None:
            fecha = fecha.replace(tzinfo=timezone.utc)

        return fecha

    except (ValueError, TypeError):
        return None


def fecha_actividad(registro):
    """Momento real de la actividad cuando existe; para legado, hora de recepción."""
    return registro.get("fecha_adquisicion") or registro.get("fecha")


def _intervalo_utc(inicio, fin):
    """Filtro PostgREST: adquisición nueva O recepción de filas antiguas."""
    def iso(x):
        return x.astimezone(timezone.utc).isoformat()
    t0 = iso(inicio)
    if fin is None:
        return (
            f"(fecha_adquisicion.gte.{t0},"
            f"and(fecha_adquisicion.is.null,fecha.gte.{t0}))"
        )
    t1 = iso(fin)
    return (
        f"(and(fecha_adquisicion.gte.{t0},fecha_adquisicion.lt.{t1}),"
        f"and(fecha_adquisicion.is.null,fecha.gte.{t0},fecha.lt.{t1}))"
    )


def fecha_unix_utc(segundos, nombre="hora UTC"):
    """El formato LoRa utiliza segundos Unix uint32; cero = desconocido."""
    if type(segundos) is not int or not 0 <= segundos <= 0xFFFFFFFF:
        raise ValueError(f"{nombre} inválida")
    if segundos == 0:
        return None
    instante = datetime.fromtimestamp(segundos, tz=timezone.utc)
    if not 2020 <= instante.year <= 2106:
        raise ValueError(f"{nombre} fuera de rango")
    return instante.isoformat()


def fecha_mas_reciente():
    """Último registro considerando fecha adquirida o fecha de recepción antigua."""
    fuentes = [
        {"select": "fecha_adquisicion", "fecha_adquisicion": "not.is.null",
         "order": "fecha_adquisicion.desc", "limit": 1},
        {"select": "fecha", "fecha_adquisicion": "is.null",
         "order": "fecha.desc", "limit": 1}
    ]
    candidatos = []
    for filtros in fuentes:
        filas = supabase_get("ventanas", filtros)
        if filas:
            valor = filas[0].get("fecha_adquisicion") or filas[0].get("fecha")
            instante = interpretar_fecha(valor)
            if instante is not None:
                candidatos.append(instante)
    return max(candidatos) if candidatos else None


def fecha_local(valor):

    fecha = interpretar_fecha(valor)

    if fecha is None:
        return "--"

    return fecha.astimezone(ZONA).strftime(
        "%d/%m/%Y %H:%M:%S"
    )


def rango_dia(fecha_texto):

    dia = datetime.strptime(
        fecha_texto,
        "%Y-%m-%d"
    ).date()

    inicio = datetime(
        dia.year,
        dia.month,
        dia.day,
        tzinfo=ZONA
    )

    fin = inicio + timedelta(days=1)

    return (
        inicio.astimezone(timezone.utc),
        fin.astimezone(timezone.utc)
    )


# ============================================================
# CONSULTA DE VENTANAS
# ============================================================

def consultar_ventanas(
    horas=None,
    fecha=None,
    prueba_id=None,
    maximo=10000,
    hora_inicio=None,
    rango=None
):
    """Filtra por adquisición real, con compatibilidad de registros antiguos."""
    filtros = {"select": "*", "order": "fecha.desc,id.desc"}
    if prueba_id is not None:
        filtros["prueba_id"] = f"eq.{prueba_id}"

    if rango is not None:
        filtros["or"] = _intervalo_utc(*rango)
    elif hora_inicio is not None:
        if hora_inicio.tzinfo is None:
            raise ValueError("La hora debe tener zona horaria")
        filtros["or"] = _intervalo_utc(hora_inicio, hora_inicio + timedelta(hours=1))
    elif fecha:
        inicio, fin = rango_dia(fecha)
        filtros["or"] = _intervalo_utc(inicio, fin)
    elif horas:
        desde = datetime.now(timezone.utc) - timedelta(hours=horas)
        filtros["or"] = _intervalo_utc(desde, None)

    registros = []
    tamano_pagina = 1000
    desplazamiento = 0
    while maximo is None or desplazamiento < maximo:
        cantidad = tamano_pagina if maximo is None else min(tamano_pagina, maximo - desplazamiento)
        params = dict(filtros, limit=cantidad, offset=desplazamiento)
        bloque = supabase_get("ventanas", params)
        registros.extend(bloque)
        if len(bloque) < cantidad:
            break
        desplazamiento += len(bloque)

    # La recepción puede ocurrir mucho después de la toma de datos.
    registros.sort(key=lambda r: (
        str(fecha_actividad(r) or ""), int(r.get("id") or 0)
    ), reverse=True)
    return registros


# ============================================================
# VALIDACION DE VENTANAS
# ============================================================

def numero(
    valor,
    nombre,
    minimo=None,
    maximo=None
):

    if valor is None or valor == "":
        return None

    if isinstance(valor, str):

        if valor.lower() in (
            "nan",
            "na",
            "null",
            "none"
        ):
            return None

    if isinstance(valor, bool):
        raise ValueError(
            f"{nombre} inválido"
        )

    try:
        valor = float(valor)

    except (ValueError, TypeError):
        raise ValueError(
            f"{nombre} inválido"
        )

    if not math.isfinite(valor):
        return None

    if minimo is not None and valor < minimo:
        raise ValueError(
            f"{nombre} fuera de rango"
        )

    if maximo is not None and valor > maximo:
        raise ValueError(
            f"{nombre} fuera de rango"
        )

    return valor


def convertir_ventana(datos, modo="investigador"):

    if not isinstance(datos, dict):
        raise ValueError("Ventana inválida")

    n = datos.get(
        "numero_ventana",
        datos.get("NUM_VENTANA")
    )

    clase = datos.get(
        "comportamiento",
        datos.get("CLASE_ID")
    )

    if n is None or clase is None:
        raise ValueError(
            "Faltan datos de ventana"
        )

    try:

        n = int(n)
        clase = int(clase)

    except (ValueError, TypeError):

        raise ValueError(
            "Número o clase inválidos"
        )

    if n < 1 or clase not in (0, 1, 2, 3, 4, 5):
        raise ValueError(
            "Ventana o clase inválida"
        )

    resultado = {
        "numero_ventana": n,
        "comportamiento": clase,
        "latitud": numero(
            datos.get(
                "latitud",
                datos.get("LATITUD")
            ),
            "latitud",
            -90,
            90
        ),
        "longitud": numero(
            datos.get(
                "longitud",
                datos.get("LONGITUD")
            ),
            "longitud",
            -180,
            180
        ),
        "hdop": numero(
            datos.get(
                "hdop",
                datos.get("HDOP")
            ),
            "hdop",
            0
        )
    }

    lista = datos.get("caracteristicas")

    if lista is not None:

        if (
            not isinstance(lista, list)
            or len(lista) != 19
        ):
            raise ValueError(
                "Se requieren 19 características"
            )

    for i in range(19):

        campo = (
            f"caracteristica_{i + 1:02d}"
        )

        if lista is not None:

            valor = lista[i]

        else:

            valor = datos.get(
                campo,
                datos.get(
                    CARACTERISTICAS[i]
                )
            )

        valor = numero(
            valor,
            campo
        )

        if valor is None and modo != "usuario":
            raise ValueError(
                f"Falta {campo}"
            )

        resultado[campo] = valor

    return resultado


# ============================================================
# SEGURIDAD
# ============================================================

def token_valido():

    recibido = request.headers.get(
        "X-Import-Token",
        ""
    )

    return bool(
        IMPORT_TOKEN
        and hmac.compare_digest(
            recibido,
            IMPORT_TOKEN
        )
    )


def administrador_autenticado():

    return (
        session.get("administrador")
        is True
    )


def csrf_valido():

    recibido = request.headers.get(
        "X-CSRF-Token",
        ""
    )

    esperado = session.get(
        "csrf_token",
        ""
    )

    return bool(
        esperado
        and hmac.compare_digest(
            recibido,
            esperado
        )
    )


@app.after_request
def seguridad_respuesta(respuesta):

    if request.path.startswith("/admin"):

        respuesta.headers[
            "Cache-Control"
        ] = "no-store, private"

        respuesta.headers[
            "X-Frame-Options"
        ] = "DENY"

        respuesta.headers[
            "X-Content-Type-Options"
        ] = "nosniff"

    return respuesta


# ============================================================
# PRUEBAS: ID NUMERICO COMPATIBLE CON SUPABASE
# ============================================================

def crear_prueba(registros, modo=None):
    """Crea la prueba padre y devuelve su ID bigint."""
    dispositivo = consultar_dispositivo()
    if not dispositivo:
        raise RuntimeError("Dispositivo no encontrado en Supabase")

    if modo is None:
        modo = dispositivo.get("modo_actual") or "investigador"
    if modo not in ("usuario", "investigador"):
        raise ValueError("Modo de prueba inválido")

    creadas = supabase_post("pruebas", {
        "dispositivo_id": dispositivo["id"],
        "modo": modo,
        "estado": "en_curso",
        "bloques_recibidos": 0
    })
    if not creadas or "id" not in creadas[0]:
        raise RuntimeError("Supabase no devolvio el ID de la prueba")
    return int(creadas[0]["id"])


def finalizar_prueba(prueba_id, bloques=1):
    """Marca la prueba como finalizada luego de guardar sus ventanas."""
    supabase_patch("pruebas", {"id": f"eq.{prueba_id}"}, {
        "estado": "finalizada",
        "fecha_fin": fecha_utc(),
        "bloques_recibidos": bloques
    })


# ============================================================
# VALIDACION DE LAS 9 POSICIONES GPS POR PRUEBA
# ============================================================

def convertir_posicion_gps(datos):
    if not isinstance(datos, dict):
        raise ValueError("Posición GPS inválida")
    try:
        bloque = int(datos["bloque"])
        muestra = int(datos["muestra"])
        satelites = int(datos["satelites"])
        tiempo_ms = int(datos["tiempo_ms"])
    except (KeyError, ValueError, TypeError):
        raise ValueError("Campos GPS enteros inválidos")
    if bloque not in (1, 2, 3) or muestra not in (1, 2, 3):
        raise ValueError("Bloque o muestra GPS fuera de rango")
    if not 0 <= satelites <= 100 or tiempo_ms < 0:
        raise ValueError("Satélites o tiempo GPS inválidos")
    lat = numero(datos.get("latitud"), "latitud", -90, 90)
    lon = numero(datos.get("longitud"), "longitud", -180, 180)
    hdop = numero(datos.get("hdop"), "hdop", 0)
    if lat is None or lon is None:
        raise ValueError("Coordenadas GPS faltantes")
    # Fecha/hora UTC medida por el GPS, no fecha de recepción en Render.
    # Opcional para mantener compatibilidad con transmisiones antiguas.
    fecha_gps = datos.get("fecha_gps")
    if fecha_gps is not None:
        if not isinstance(fecha_gps, str):
            raise ValueError("fecha_gps debe ser una fecha ISO 8601 con zona horaria")
        try:
            instante = datetime.fromisoformat(fecha_gps.replace("Z", "+00:00"))
        except ValueError as error:
            raise ValueError("fecha_gps inválida") from error
        if instante.tzinfo is None or instante.utcoffset() is None:
            raise ValueError("fecha_gps debe indicar zona horaria")
        if instante.year < 2020 or instante.year > 2106:
            raise ValueError("fecha_gps fuera de rango")
        fecha_gps = instante.astimezone(timezone.utc).isoformat()
    return {
        "bloque": bloque,
        "muestra": muestra,
        "latitud": lat,
        "longitud": lon,
        "satelites": satelites,
        "hdop": hdop,
        "criterio_degradado": datos.get("criterio_degradado") is True,
        "tiempo_ms": tiempo_ms,
        "fecha_gps": fecha_gps
    }


def consultar_posiciones_gps(prueba_id):
    return supabase_get("posiciones_gps", {
        "select": "*", "prueba_id": f"eq.{prueba_id}",
        "order": "bloque.asc,muestra.asc", "limit": 100
    })


# ============================================================
# RECEPCION LEGADA DE VENTANAS (COMPATIBILIDAD)
# ============================================================

@app.route(
    "/api/ventanas",
    methods=["POST"]
)
def recibir_ventanas():

    if not token_valido():

        return jsonify({
            "error": "Token incorrecto"
        }), 403

    contenido = request.get_json(
        silent=True
    )

    if isinstance(contenido, list):

        lista = contenido
        modo = None
        gps_entrada = None

    elif isinstance(contenido, dict):

        lista = contenido.get(
            "ventanas",
            []
        )
        modo = contenido.get("modo")
        gps_entrada = contenido.get("posiciones_gps")

    else:

        return jsonify({
            "error": "JSON inválido"
        }), 400

    if not isinstance(lista, list) or len(lista) == 0:
        return jsonify({
        "error": "Se requiere al menos una ventana"
    }), 400

    try:

        if modo is None:
            # Compatibilidad con emisores anteriores.
            dispositivo = consultar_dispositivo()
            if not dispositivo:
                raise RuntimeError("Dispositivo no encontrado")
            modo = dispositivo.get("modo_actual") or "investigador"

        if modo not in ("usuario", "investigador"):
            raise ValueError("Modo inválido")

        registros = [
            convertir_ventana(v, modo=modo)
            for v in lista
        ]

        numeros = [
            v["numero_ventana"]
            for v in registros
        ]

        if len(set(numeros)) != len(numeros):

            raise ValueError(
                "Ventanas repetidas en el lote"
            )

        # El protocolo nuevo envía 9 posiciones GPS, 3 por bloque.
        # Para cargas CSV/antiguas se admite que no vengan por separado.
        gps_registros = None
        if gps_entrada is not None:
            if not isinstance(gps_entrada, list) or len(gps_entrada) != 9:
                raise ValueError("Se requieren exactamente 9 posiciones GPS")
            gps_registros = [convertir_posicion_gps(g) for g in gps_entrada]
            pares = {(g["bloque"], g["muestra"]) for g in gps_registros}
            if len(pares) != 9:
                raise ValueError("Posiciones GPS repetidas o faltantes")

        # ID bigint generado por la tabla public.pruebas.
        # Compatible con la FK ventanas.prueba_id.
        prueba_id = crear_prueba(registros, modo=modo)

        for registro in registros:
            registro["prueba_id"] = prueba_id
            registro["numero_bloque"] = 1

        # En caso de fallo, la prueba queda en_curso y no se confirma.
        # Eliminar manualmente las pruebas parciales desde Administración.
        guardados = supabase_post("ventanas", registros)
        if len(guardados) != len(registros):
            raise RuntimeError("No se confirmaron todas las ventanas")

        gps_guardados = []
        if gps_registros is not None:
            for g in gps_registros:
                g["prueba_id"] = prueba_id
            gps_guardados = supabase_post("posiciones_gps", gps_registros)
            if len(gps_guardados) != 9:
                raise RuntimeError("No se confirmaron las 9 posiciones GPS")

        finalizar_prueba(prueba_id)

        return jsonify({
            "estado": "OK",
            "prueba_id": prueba_id,
            "modo": modo,
            "ventanas_recibidas": len(registros),
            "ventanas_guardadas": len(guardados),
            "posiciones_gps_guardadas": len(gps_guardados)
        }), 201

    except ValueError as error:

        return jsonify({
            "error": str(error)
        }), 400

    except (
        requests.RequestException,
        RuntimeError
    ):

        app.logger.exception(
            "Error guardando ventanas"
        )

        return jsonify({
            "error": (
                "Error al guardar en Supabase"
            )
        }), 502


# ============================================================
# HELTEC V3 - PROTOCOLO BINARIO PIP V1
# ============================================================

def _autorizacion_heltec():
    auth = request.headers.get("Authorization", "")
    token = auth[7:] if auth.startswith("Bearer ") else ""
    return bool(IMPORT_TOKEN and hmac.compare_digest(token, IMPORT_TOKEN))


def _decodificar_paquetes_pip(datos):
    """Decodifica PIP V1 con GPS UTC y extensión T+B sin alterar la cabecera.

    T + uint32 inicio de prueba; B + 3 uint32 inicios de bloques IMU.
    La extensión es posterior al bloque GPS y anterior a las clases de usuario.
    Los paquetes previos sin T+B también se aceptan.
    """
    paquetes = datos.get("packets")
    if not isinstance(paquetes, list) or not 1 <= len(paquetes) <= 51:
        raise ValueError("Cantidad de paquetes inválida")
    modo = datos.get("mode")
    if type(modo) is not int or modo not in (1, 2):
        raise ValueError("Modo inválido")
    test_id = datos.get("test_id")
    if type(test_id) is not int or not 0 < test_id <= 0xffffffff:
        raise ValueError("test_id inválido")
    esperado = datos.get("window_count")
    if type(esperado) is not int or not 1 <= esperado <= 150:
        raise ValueError("window_count inválido")
    incompleta = datos.get("incomplete")
    if type(incompleta) is not bool or (not incompleta and esperado != 150) or (incompleta and esperado < MIN_VENTANAS_RECUPERACION):
        raise ValueError("Indicador de prueba incompleta inválido")
    if datos.get("packet_count") != len(paquetes):
        raise ValueError("packet_count no coincide")

    ventanas, gps = [], []
    bateria_lora = None
    inicio_prueba_utc = None
    inicios_bloques_utc = [None, None, None]
    for indice, hexdata in enumerate(paquetes):
        if not isinstance(hexdata, str) or len(hexdata) > 510:
            raise ValueError("Paquete inválido")
        try:
            b = bytes.fromhex(hexdata)
        except ValueError:
            raise ValueError("Paquete hexadecimal inválido")
        if len(b) < 13 or len(b) > 255:
            raise ValueError("Longitud de paquete inválida")
        magic, version, tipo, pid, ix, total = struct.unpack_from('<2sBBIHH', b)
        if magic != b'PC' or version != 1 or pid != test_id or ix != indice or total != len(paquetes):
            raise ValueError("Cabecera PIP inválida")
        pos = 12
        if indice == 0:
            if tipo != (2 if modo == 1 else 3):
                raise ValueError("Tipo de paquete GPS inválido")
            n = b[pos]
            pos += 1
            if n > 3:
                raise ValueError("Cantidad de posiciones GPS inválida (máximo 3)")

            # Formato antiguo: bloque(1), lat_i32(4), lon_i32(4),
            # HDOP_f32(4, solo investigador).
            # Formato nuevo: mismo contenido + unix_utc_u32(4) por posición.
            tam_anterior = 13 if modo == 2 else 9
            resto_usuario = 2 + esperado if modo == 1 else 0
            largo_anterior = 13 + n * tam_anterior + resto_usuario
            largo_nuevo = largo_anterior + n * 4
            # PIP V1 admite extension T+B (18 bytes) y opcionalmente
            # E (29 bytes): ensayoId_u32 + 3*(mV_u16,pct_u8,USB_u8,seg_u32).
            # Compatible con paquetes antiguos sin ninguna extension.
            formatos = []
            if n > 0:
                formatos.extend([
                    (largo_nuevo + 18 + 29, True, True, True),
                    (largo_nuevo + 18, True, True, False),
                    (largo_nuevo, True, False, False),
                ])
            else:
                formatos.extend([
                    (largo_anterior + 18 + 29, False, True, True),
                    (largo_anterior + 18, False, True, False),
                ])
            formatos.append((largo_anterior, False, False, False))
            formato = next((f for f in formatos if len(b) == f[0]), None)
            if formato is None:
                raise ValueError("Longitud GPS incompatible con formato PIP V1")
            _, con_hora_gps, con_marca_tiempos, con_bateria_lora = formato

            for _ in range(n):
                bloque, lat, lon = struct.unpack_from('<Bii', b, pos)
                pos += 9
                hdop = None
                if modo == 2:
                    hdop = struct.unpack_from('<f', b, pos)[0]
                    pos += 4
                    if not math.isfinite(hdop) or hdop < 0:
                        raise ValueError("HDOP inválido")
                fecha_gps = None
                if con_hora_gps:
                    unix_utc = struct.unpack_from('<I', b, pos)[0]
                    pos += 4
                    if unix_utc:
                        # Evitar fechas ficticias cuando aún no hay hora GNSS válida.
                        if unix_utc < 1577836800:  # 01/01/2020 UTC
                            raise ValueError("Hora GPS anterior a 2020")
                        fecha_gps = datetime.fromtimestamp(
                            unix_utc, tz=timezone.utc
                        ).isoformat()
                if bloque not in (1, 2, 3) or any(g['bloque'] == bloque for g in gps):
                    raise ValueError("Bloque GPS inválido o duplicado")
                latitud, longitud = lat / 1e7, lon / 1e7
                if not -90 <= latitud <= 90 or not -180 <= longitud <= 180:
                    raise ValueError("Coordenadas fuera de rango")
                gps.append({
                    'bloque': bloque,
                    'latitud': latitud,
                    'longitud': longitud,
                    'hdop': hdop,
                    'fecha_gps': fecha_gps
                })
            if con_marca_tiempos:
                if b[pos:pos + 1] != b'T' or b[pos + 5:pos + 6] != b'B':
                    raise ValueError("Marcas de extensión horaria T+B inválidas")
                inicio_prueba_utc = fecha_unix_utc(
                    struct.unpack_from('<I', b, pos + 1)[0], "inicio de prueba"
                )
                inicios_bloques_utc = [
                    fecha_unix_utc(struct.unpack_from('<I', b, pos + 6 + j * 4)[0],
                                   f"inicio del bloque {j + 1}")
                    for j in range(3)
                ]
                pos += 18
            if con_bateria_lora:
                if b[pos:pos+1] != b'E' or pos + 29 > len(b):
                    raise ValueError("Extensión de batería E inválida")
                ensayo_bateria_id = struct.unpack_from('<I', b, pos+1)[0]
                pos += 5
                if ensayo_bateria_id == 0:
                    raise ValueError("Identificador de batería inválido")
                muestras_bat = []
                for bloque_bat in range(1, 4):
                    mv, porcentaje, usb, segundos = struct.unpack_from('<HBBI', b, pos)
                    pos += 8
                    if (mv and not 2000 <= mv <= 5000) or (porcentaje > 100 and porcentaje != 255) or usb not in (0, 1, 2):
                        raise ValueError("Medición de batería fuera de rango")
                    if segundos == 0xFFFFFFFF:
                        continue
                    if segundos > 86400 * 365 * 10:
                        raise ValueError("Tiempo acumulado de batería fuera de rango")
                    muestras_bat.append({
                        'bloque': bloque_bat,
                        'horas_uso': round(segundos / 3600.0, 6),
                        'voltaje_v': round(mv/1000.0, 3) if mv else None,
                        'bateria_pct': porcentaje if porcentaje != 255 else None,
                        'usb_conectado': None if usb == 2 else bool(usb),
                    })
                bateria_lora = {'id': ensayo_bateria_id, 'muestras': muestras_bat}
            if modo == 1:
                if pos + 2 > len(b):
                    raise ValueError("Cantidad de ventanas truncada")
                cantidad = struct.unpack_from('<H', b, pos)[0]
                pos += 2
                if cantidad != esperado or pos + cantidad != len(b):
                    raise ValueError("Clases incompletas")
                for i in range(cantidad):
                    clase = b[pos + i]
                    if clase > 5:
                        raise ValueError("Clase inválida")
                    ventanas.append({'numero_ventana': i + 1, 'comportamiento': clase})
                pos += cantidad
        else:
            if modo != 2 or tipo != 4:
                raise ValueError("Paquete IMU inesperado")
            n = b[pos]
            pos += 1
            if not 1 <= n <= 3 or pos + 79 * n != len(b):
                raise ValueError("Paquete IMU truncado")
            for _ in range(n):
                num, clase = struct.unpack_from('<HB', b, pos)
                pos += 3
                if clase > 5:
                    raise ValueError("Clase inválida")
                caracteristicas = struct.unpack_from('<19f', b, pos)
                pos += 76
                if not all(math.isfinite(v) for v in caracteristicas):
                    raise ValueError("Características inválidas")
                v = {'numero_ventana': num, 'comportamiento': clase}
                for j, valor in enumerate(caracteristicas, 1):
                    v[f'caracteristica_{j:02d}'] = float(valor)
                ventanas.append(v)
        if pos != len(b):
            raise ValueError("Bytes sobrantes en paquete")
    if len(ventanas) != esperado or sorted(v['numero_ventana'] for v in ventanas) != list(range(1, esperado + 1)):
        raise ValueError("Ventanas faltantes o repetidas")
    if modo == 2 and len(paquetes) != 1 + (esperado + 2) // 3:
        raise ValueError("Cantidad de paquetes IMU incorrecta")
    return ventanas, gps, inicio_prueba_utc, inicios_bloques_utc, bateria_lora


@app.route('/api/collar/command', methods=['GET'])
def heltec_consultar_orden():
    if not _autorizacion_heltec():
        return jsonify({'error': 'No autorizado'}), 403
    try:
        dispositivo = consultar_dispositivo()
        if not dispositivo:
            return jsonify({'error': 'Dispositivo no encontrado'}), 404
        comandos = supabase_get('comandos', {
            'select': 'id,tipo,valor',
            'dispositivo_id': f"eq.{dispositivo['id']}",
            'estado': 'eq.pendiente',
            'order': 'id.asc', 'limit': 100
        })
        if not comandos:
            return jsonify({'revision': 0, 'action': 'none'})
        # CANCEL tiene prioridad absoluta, incluso sobre STOP y START.
        elegido = next((c for c in reversed(comandos) if c['tipo'] == 'cancelar'), None)
        if elegido is None:
            elegido = next((c for c in reversed(comandos) if c['tipo'] == 'detener'), None)
        if elegido is None:
            elegido = comandos[-1]
        tipo, valor = elegido['tipo'], elegido.get('valor')
        if tipo == 'cancelar':
            action, mode = 'cancel', None
        elif tipo == 'detener':
            action, mode = 'stop', None
        elif tipo in ('cambiar_modo', 'nueva_prueba'):
            if valor not in ('usuario', 'investigador'):
                valor = dispositivo.get('modo_actual') or 'usuario'
            action, mode = 'start', 1 if valor == 'usuario' else 2
        else:
            return jsonify({'error': 'Comando desconocido'}), 409
        return jsonify({'revision': elegido['id'], 'action': action, 'mode': mode})
    except (requests.RequestException, RuntimeError):
        app.logger.exception('Error consultando orden Heltec')
        return jsonify({'error': 'Error consultando Supabase'}), 502


@app.route('/api/collar/cancel/ack', methods=['POST'])
def confirmar_cancelacion_heltec():
    if not _autorizacion_heltec():
        return jsonify({'error': 'No autorizado'}), 403
    datos = request.get_json(silent=True)
    if not isinstance(datos, dict) or type(datos.get('revision')) is not int or datos['revision'] <= 0 or datos.get('confirmed') is not True:
        return jsonify({'error': 'Confirmación inválida'}), 400
    try:
        dispositivo = consultar_dispositivo()
        if not dispositivo:
            return jsonify({'error': 'Dispositivo no encontrado'}), 404
        id_orden = datos['revision']
        registros = supabase_get('comandos', {
            'select': 'id,tipo,estado', 'id': f'eq.{id_orden}',
            'dispositivo_id': f"eq.{dispositivo['id']}", 'limit': 1
        })
        if not registros or registros[0]['tipo'] != 'cancelar':
            return jsonify({'error': 'Cancelación inexistente'}), 404
        if registros[0]['estado'] != 'confirmado':
            supabase_patch('comandos', {'id': f'eq.{id_orden}', 'estado': 'eq.pendiente'}, {
                'estado': 'confirmado', 'fecha_confirmacion': fecha_utc()
            })
        return jsonify({'estado': 'OK', 'revision': id_orden})
    except (requests.RequestException, RuntimeError):
        app.logger.exception('Error confirmando cancelación')
        return jsonify({'error': 'Error de Supabase'}), 502


@app.route('/api/collar/stop/ack', methods=['POST'])
def confirmar_stop_heltec():
    if not _autorizacion_heltec():
        return jsonify({'error': 'No autorizado'}), 403
    datos = request.get_json(silent=True)
    if not isinstance(datos, dict) or type(datos.get('revision')) is not int or datos['revision'] <= 0 or datos.get('confirmed') is not True:
        return jsonify({'error': 'Confirmación inválida'}), 400
    try:
        dispositivo = consultar_dispositivo()
        if not dispositivo:
            return jsonify({'error': 'Dispositivo no encontrado'}), 404
        id_orden = datos['revision']
        registros = supabase_get('comandos', {
            'select': 'id,tipo,estado', 'id': f'eq.{id_orden}',
            'dispositivo_id': f"eq.{dispositivo['id']}", 'limit': 1
        })
        if not registros or registros[0]['tipo'] != 'detener':
            return jsonify({'error': 'Orden STOP inexistente'}), 404
        if registros[0]['estado'] != 'confirmado':
            supabase_patch('comandos', {'id': f'eq.{id_orden}', 'estado': 'eq.pendiente'}, {
                'estado': 'confirmado', 'fecha_confirmacion': fecha_utc()
            })
        return jsonify({'estado': 'OK', 'revision': id_orden})
    except (requests.RequestException, RuntimeError):
        app.logger.exception('Error confirmando STOP')
        return jsonify({'error': 'Error de Supabase'}), 502


@app.route('/api/collar/results', methods=['POST'])
def heltec_guardar_resultado():
    if not _autorizacion_heltec():
        return jsonify({'error': 'No autorizado'}), 403
    datos = request.get_json(silent=True)
    if not isinstance(datos, dict):
        return jsonify({'error': 'JSON inválido'}), 400
    if 'degradada_por_memoria' in datos:
        return jsonify({'error': 'Conversion reservada al protocolo Dragino'}), 400
    return _guardar_resultado_pip(datos)


def guardar_bateria_lora(collar_id, test_id, telemetria, posiciones, inicios_bloques_utc):
    """Almacena muestras por bloque en tablas existentes; no usa CSV.

    Reintentos: UNIQUE(ensayo_id,test_id,bloque) evita duplicados.
    El ID de ensayo lo genera la TTGO al ejecutar BAT_INICIAR.
    """
    muestras = telemetria['muestras']
    if not muestras:
        return
    huella = hashlib.sha256(
        f"PIPBAT_LORA2:{collar_id}:{telemetria['id']}".encode('utf-8')
    ).hexdigest()
    ensayos = supabase_get('ensayos_bateria', {
        'select': 'id,total_muestras,duracion_horas,fecha_inicio_utc,fecha_fin_utc',
        'datos_hash': f'eq.{huella}', 'limit': 1
    })
    gps_por_bloque = {g['bloque']: g.get('fecha_gps') for g in posiciones}
    for m in muestras:
        # Referencia temporal aproximada del bloque, sin usar recepción.
        m['fecha_utc'] = (inicios_bloques_utc[m['bloque']-1]
                           or gps_por_bloque.get(m['bloque']))
    fechas = [m['fecha_utc'] for m in muestras if m['fecha_utc']]
    primera = min(fechas) if fechas else None
    ultima = max(fechas) if fechas else None
    es_nuevo = not ensayos
    if es_nuevo:
        nuevos = supabase_post('ensayos_bateria', {
            'nombre': f'Ensayo {telemetria["id"]}',
            'dispositivo': collar_id,
            'fecha_inicio_utc': primera,
            'fecha_fin_utc': ultima,
            'duracion_horas': max(m['horas_uso'] for m in muestras),
            'total_muestras': 1,  # requisito existente; se actualiza abajo
            'datos_hash': huella,
        })
        if not nuevos:
            raise RuntimeError('No se creó el ensayo de batería')
        ensayo = nuevos[0]
    else:
        ensayo = ensayos[0]
    eid = ensayo['id']
    anteriores = supabase_get('muestras_bateria', {
        'select': 'numero_muestra,test_id,bloque',
        'ensayo_id': f'eq.{eid}', 'test_id': f'eq.{test_id}', 'limit': 100
    })
    bloques_existentes = {int(r['bloque']) for r in anteriores if r['bloque'] is not None}
    ultimo_num = supabase_get('muestras_bateria', {
        'select': 'numero_muestra', 'ensayo_id': f'eq.{eid}',
        'order': 'numero_muestra.desc', 'limit': 1
    })
    siguiente = int(ultimo_num[0]['numero_muestra']) + 1 if ultimo_num else 1
    nuevas = []
    for m in muestras:
        if m['bloque'] in bloques_existentes:
            continue
        nuevas.append({
            'ensayo_id': eid,
            'numero_muestra': siguiente,
            'test_id': test_id,
            'bloque': m['bloque'],
            'horas_uso': m['horas_uso'],
            'fecha_utc': m['fecha_utc'],
            'voltaje_v': m['voltaje_v'],
            'bateria_pct': m['bateria_pct'],
            'usb_conectado': m['usb_conectado']
        })
        siguiente += 1
    if nuevas:
        guardadas = supabase_post('muestras_bateria', nuevas)
        if len(guardadas) != len(nuevas):
            raise RuntimeError('No se confirmaron las muestras de batería')
    # Los metadatos se recuperan correctamente incluso ante reintentos HTTP.
    resumen = {
        'total_muestras': max(1, siguiente - 1),
        'duracion_horas': max(float(ensayo.get('duracion_horas') or 0),
                             max(m['horas_uso'] for m in muestras)),
    }
    if primera and (not ensayo.get('fecha_inicio_utc') or primera < ensayo['fecha_inicio_utc']):
        resumen['fecha_inicio_utc'] = primera
    if ultima and (not ensayo.get('fecha_fin_utc') or ultima > ensayo['fecha_fin_utc']):
        resumen['fecha_fin_utc'] = ultima
    supabase_patch('ensayos_bateria', {'id': f'eq.{eid}'}, resumen)


def _guardar_resultado_pip(datos):
    """Decodifica y guarda la prueba; compartido por Heltec y Dragino."""
    try:
        collar_id = datos.get('collar_id')
        if not isinstance(collar_id, str) or not 1 <= len(collar_id) <= 80:
            raise ValueError('collar_id inválido')
        ventanas, posiciones, inicio_prueba_utc, inicios_bloques_utc, bateria_lora = _decodificar_paquetes_pip(datos)
        test_id = datos['test_id']
        modo = 'usuario' if datos['mode'] == 1 else 'investigador'
        degradada = datos.get('degradada_por_memoria', False)
        if type(degradada) is not bool or (degradada and modo != 'usuario'):
            raise ValueError('Indicador de degradacion invalido')
        # Una restricción UNIQUE en ingestas_lora impide confirmar duplicados.
        existentes = supabase_get('ingestas_lora', {
            'select': 'prueba_id,estado', 'collar_id': f'eq.{collar_id}',
            'test_id': f'eq.{test_id}', 'limit': 1
        })
        if existentes and existentes[0]['estado'] == 'finalizada':
            return jsonify({'saved': True, 'test_id': test_id, 'prueba_id': existentes[0]['prueba_id']})
        if existentes:
            prueba_id = int(existentes[0]['prueba_id'])
        else:
            prueba_id = crear_prueba(ventanas, modo=modo)
            supabase_post('ingestas_lora', {
                'collar_id': collar_id, 'test_id': test_id,
                'prueba_id': prueba_id, 'estado': 'en_curso'
            })
        # Guardar las horas originales de inicio de la TTGO (UTC), sin
        # confundirlas con la fecha de recepción / finalización en Render.
        metadatos_horarios = {
            "fecha_inicio_adquisicion": inicio_prueba_utc,
            "inicio_bloque_1_utc": inicios_bloques_utc[0],
            "inicio_bloque_2_utc": inicios_bloques_utc[1],
            "inicio_bloque_3_utc": inicios_bloques_utc[2]
        }
        # Una ingesta previamente incompleta puede haber nacido como Investigador.
        # No se modifica el modo global solicitado al collar.
        if degradada:
            metadatos_horarios.update(modo='usuario', degradada_por_memoria=True)
        supabase_patch('pruebas', {'id': f'eq.{prueba_id}'}, metadatos_horarios)

        # Reintentos tras fallos parciales: borrar solamente filas de esta prueba.
        supabase_delete('ventanas', {'prueba_id': f'eq.{prueba_id}'})
        supabase_delete('posiciones_gps', {'prueba_id': f'eq.{prueba_id}'})
        for v in ventanas:
            numero_ventana = v['numero_ventana']
            bloque = (numero_ventana - 1) // 50 + 1
            inicio_bloque = inicios_bloques_utc[bloque - 1]
            instante = interpretar_fecha(inicio_bloque) if inicio_bloque else None
            # Los segundos exactos por ventana se guardan en LittleFS, pero
            # el protocolo LoRa solo transmite el inicio de cada bloque IMU.
            # Reconstrucción NOMINAL (3 s/ventana): se marca como estimada.
            fecha_ventana = (
                (instante + timedelta(seconds=((numero_ventana - 1) % 50) * 3)).isoformat()
                if instante is not None else None
            )
            v.update({
                'prueba_id': prueba_id,
                'numero_bloque': bloque,
                'latitud': None, 'longitud': None, 'hdop': None,
                'fecha_adquisicion': fecha_ventana,
                'fecha_adquisicion_estimada': fecha_ventana is not None
            })
        guardadas = supabase_post('ventanas', ventanas)
        if len(guardadas) != len(ventanas):
            raise RuntimeError('No se confirmaron todas las ventanas')
        # Una posición GPS por bloque; fecha_gps es UTC real o NULL en firmware anterior.
        # La columna public.posiciones_gps.fecha_gps debe existir antes de desplegar.
        gps_filas = [dict(g, prueba_id=prueba_id, muestra=1, satelites=0,
                          tiempo_ms=0, criterio_degradado=False) for g in posiciones]
        # Si no hubo fix GPS, no insertar filas vacías ni posiciones inventadas.
        guardadas_gps = supabase_post('posiciones_gps', gps_filas) if gps_filas else []
        if len(guardadas_gps) != len(gps_filas):
            raise RuntimeError('No se confirmaron todas las posiciones GPS recibidas')
        bloques_sin_gps = sorted(set((1, 2, 3)) - {g['bloque'] for g in posiciones})
        app.logger.info('PIP test_id=%s: GPS=%s/3; bloques sin GPS=%s',
                        test_id, len(guardadas_gps), bloques_sin_gps)
        if bateria_lora and bateria_lora['muestras']:
            # Se confirma la prueba solamente después de guardar también
            # la telemetría de batería; los reintentos son idempotentes.
            guardar_bateria_lora(
                collar_id, test_id, bateria_lora, posiciones, inicios_bloques_utc
            )
        finalizar_prueba(prueba_id, bloques=3)
        supabase_patch('ingestas_lora', {'collar_id': f'eq.{collar_id}',
                                       'test_id': f'eq.{test_id}'}, {'estado': 'finalizada'})
        return jsonify({'saved': True, 'test_id': test_id, 'prueba_id': prueba_id,
                        'ventanas_guardadas': len(guardadas),
                        'gps_guardados': len(guardadas_gps),
                        'bloques_sin_gps': bloques_sin_gps}), 201
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    except (requests.RequestException, RuntimeError):
        app.logger.exception('Error persistiendo prueba LoRa')
        return jsonify({'error': 'No se confirmó el guardado completo'}), 502


# ============================================================
# AGRUPACION DE PRUEBAS
# ============================================================

def agrupar_pruebas(registros):

    grupos = {}

    # Las pruebas nuevas tienen un ID real.

    for registro in registros:

        prueba_id = registro.get(
            "prueba_id"
        )

        if prueba_id is not None:

            grupos.setdefault(
                str(prueba_id),
                []
            ).append(registro)

    # Compatibilidad con registros anteriores.
    # La agrupación histórica es aproximada.

    antiguos = [
        r for r in registros
        if not r.get("prueba_id")
    ]

    antiguos.sort(
        key=lambda r: (
            str(fecha_actividad(r) or ""),
            int(r.get("id") or 0)
        )
    )

    for inicio in range(
        0,
        len(antiguos),
        10
    ):

        bloque = antiguos[
            inicio:inicio + 10
        ]

        identificador = (
            f"anterior_{inicio // 10 + 1}"
        )

        grupos[identificador] = bloque

    pruebas = []

    for identificador, ventanas in grupos.items():

        ventanas.sort(
            key=lambda r: (
                int(
                    r.get("numero_ventana")
                    or 0
                ),
                int(r.get("id") or 0)
            )
        )

        fechas = [
            str(fecha_actividad(r))
            for r in ventanas
            if fecha_actividad(r)
        ]

        fecha = (
            max(fechas)
            if fechas
            else None
        )

        conteos = Counter()

        for ventana in ventanas:

            clase = ventana.get(
                "comportamiento"
            )

            if clase is not None:

                try:

                    clase = int(clase)

                    if clase in (0, 1, 2, 3, 4, 5):
                        conteos[clase] += 1

                except (
                    ValueError,
                    TypeError
                ):
                    pass

        dominante = (
            conteos.most_common(1)[0][0]
            if conteos
            else None
        )

        comportamiento = (
            NOMBRES[dominante]
            if dominante is not None
            else "--"
        )

        pruebas.append({
            "id": identificador,
            "fecha": fecha,
            "fecha_local": fecha_local(fecha),
            "cantidad": len(ventanas),
            "comportamiento": comportamiento,
            "conteos": {
                str(i): conteos.get(i, 0)
                for i in range(6)
            },
            "antigua": str(identificador).startswith(
                "anterior_"
            )
        })

    pruebas.sort(
        key=lambda p: (
            p.get("fecha") or ""
        ),
        reverse=True
    )

    return pruebas, grupos


# ============================================================
# AGRUPACION HORARIA PARA LA WEB Y DESCARGAS
# ============================================================

def clave_de_hora(valor):
    """Identifica una hora del reloj en Argentina según fecha en Supabase."""
    instante = interpretar_fecha(valor)
    if instante is None:
        return None
    local = instante.astimezone(ZONA)
    return f"hora_{local:%Y%m%d_%H}"


def inicio_de_hora(clave):
    """Valida una clave horaria, sin aceptar fechas ni rutas arbitrarias."""
    if not isinstance(clave, str) or not re.fullmatch(r"hora_\d{8}_\d{2}", clave):
        raise ValueError("Identificador horario inválido")
    try:
        return datetime.strptime(clave[5:], "%Y%m%d_%H").replace(tzinfo=ZONA)
    except ValueError as exc:
        raise ValueError("Hora inválida") from exc


def _filas_pruebas_paginadas(tabla, filtros):
    """Paginación estable, sin truncar pruebas ni ventanas."""
    filas = []
    while True:
        lote = supabase_get(tabla, dict(filtros, order="id.asc",
                                        limit=1000, offset=len(filas)))
        filas.extend(lote)
        if len(lote) < 1000:
            return filas


def _inicio_real_prueba(prueba, ventanas):
    for campo in ("fecha_inicio_adquisicion", "inicio_bloque_1_utc"):
        instante = interpretar_fecha(prueba.get(campo))
        if instante is not None:
            return instante
    # Compatibilidad: primera adquisición disponible de la prueba completa.
    for campo in ("fecha_adquisicion", "fecha"):
        fechas = [t for v in ventanas
                  if (t := interpretar_fecha(v.get(campo))) is not None]
        if fechas:
            return min(fechas)
    return None


def consultar_pruebas_iniciadas(inicio, fin, incluir_solapadas=False):
    """Selecciona pruebas por inicio y recupera TODAS sus ventanas.

    Las ventanas no cambian de fecha. Los candidatos por adquisición permiten
    recuperar pruebas antiguas sin metadatos horarios y descartar las que
    pertenecen a una hora/día anterior.
    """
    t0 = inicio.astimezone(timezone.utc).isoformat()
    t1 = fin.astimezone(timezone.utc).isoformat()
    columnas = "id,fecha_inicio_adquisicion,inicio_bloque_1_utc"
    padres = {str(p["id"]): p for p in _filas_pruebas_paginadas("pruebas", {
        "select": columnas,
        "or": (f"(and(fecha_inicio_adquisicion.gte.{t0},fecha_inicio_adquisicion.lt.{t1}),"
               f"and(fecha_inicio_adquisicion.is.null,inicio_bloque_1_utc.gte.{t0},"
               f"inicio_bloque_1_utc.lt.{t1}))")
    })}
    candidatas = _filas_pruebas_paginadas("ventanas", {
        "select": "*", "or": _intervalo_utc(inicio, fin)
    })
    ids = set(padres) | {str(v["prueba_id"]) for v in candidatas
                         if v.get("prueba_id") is not None}
    ids = sorted(ids, key=lambda x: int(x))
    faltantes = [pid for pid in ids if pid not in padres]
    for i in range(0, len(faltantes), 50):
        lote = faltantes[i:i+50]
        padres.update({str(p["id"]): p for p in _filas_pruebas_paginadas("pruebas", {
            "select": columnas, "id": f"in.({','.join(lote)})"
        })})
    if not incluir_solapadas:
        ids = [pid for pid in ids if (t := _inicio_real_prueba(padres.get(pid, {}), [])) is None
               or inicio <= t < fin]
    por_prueba = {}
    for i in range(0, len(ids), 50):
        lote = ids[i:i+50]
        for v in _filas_pruebas_paginadas("ventanas", {
            "select": "*", "prueba_id": f"in.({','.join(lote)})"
        }):
            por_prueba.setdefault(str(v["prueba_id"]), []).append(v)
    grupos = []
    for pid, ventanas in por_prueba.items():
        instante = _inicio_real_prueba(padres.get(pid, {}), ventanas)
        if instante is not None and (incluir_solapadas or inicio <= instante < fin):
            ventanas.sort(key=lambda v: (int(v.get("numero_ventana") or 0), int(v.get("id") or 0)))
            grupos.append((instante, ventanas))
    # No es posible reconstruir pruebas sin ID: mantener las filas históricas.
    for v in candidatas:
        if v.get("prueba_id") is None:
            instante = interpretar_fecha(fecha_actividad(v))
            if instante is not None:
                grupos.append((instante, [v]))
    grupos.sort(key=lambda g: (g[0], int(g[1][0].get("id") or 0)))
    return grupos


def _ultima_fecha_inicio_prueba():
    instante = fecha_mas_reciente()
    if instante is None:
        return None
    inicio, fin = rango_dia(instante.astimezone(ZONA).date().isoformat())
    grupos = consultar_pruebas_iniciadas(inicio, fin, incluir_solapadas=True)
    return max((t for t, _ in grupos), default=None)


def _rango_periodo_pruebas(periodo, fecha=None, horas_completas=False):
    if periodo == "historico":
        if not fecha:
            raise ValueError("Seleccioná una fecha")
        return rango_dia(fecha)
    if periodo == "ultima":
        instante = _ultima_fecha_inicio_prueba()
        return rango_dia(instante.astimezone(ZONA).date().isoformat()) if instante else None
    if periodo in ("1h", "24h"):
        ahora = datetime.now(ZONA)
        inicio = ahora - timedelta(hours=1 if periodo == "1h" else 24)
        if horas_completas:
            inicio = inicio.replace(minute=0, second=0, microsecond=0)
            ahora = ahora.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
        return inicio, ahora
    raise ValueError("Período inválido")


def consultar_hora(clave):
    inicio = inicio_de_hora(clave)
    return [v for _, ventanas in consultar_pruebas_iniciadas(inicio, inicio + timedelta(hours=1))
            for v in ventanas]


def agrupar_horas(pruebas_iniciadas):
    """Una fila por hora de INICIO de prueba, con todas sus ventanas."""
    grupos = {}
    for instante, ventanas in pruebas_iniciadas:
        clave = clave_de_hora(instante)
        if clave is not None:
            grupos.setdefault(clave, []).extend(ventanas)

    horas = []
    for clave, ventanas in grupos.items():
        inicio = inicio_de_hora(clave)
        conteos = Counter()
        ids = set()
        for ventana in ventanas:
            if ventana.get("prueba_id") is not None:
                ids.add(str(ventana["prueba_id"]))
            try:
                clase = int(ventana.get("comportamiento"))
            except (ValueError, TypeError):
                continue
            if 0 <= clase < len(NOMBRES):
                conteos[clase] += 1
        dominante = conteos.most_common(1)[0][0] if conteos else None
        horas.append({
            "id": clave,
            "fecha": inicio.isoformat(),
            "fecha_local": (f"{inicio:%d/%m/%Y} "
                             f"{inicio:%H}:00–{inicio:%H}:59"),
            "cantidad": len(ventanas),
            "cantidad_pruebas": len(ids),
            "ventanas_sin_prueba": sum(v.get("prueba_id") is None for v in ventanas),
            "pruebas_ids": sorted(ids, key=lambda x: (0, int(x)) if x.isdecimal() else (1, x)),
            "comportamiento": NOMBRES[dominante] if dominante is not None else "--",
            "conteos": {str(i): conteos.get(i, 0) for i in range(len(NOMBRES))},
        })
    horas.sort(key=lambda h: h["fecha"], reverse=True)
    return horas, grupos


# ============================================================
# FILTRO UNICO PARA TODA LA PAGINA PUBLICA
# ============================================================

def rango_personalizado(fecha, desde, hasta):
    """Intervalo local [inicio, fin); 00:00 a 00:00 es un día completo.

    Si la hora final es menor, el intervalo cruza medianoche.
    """
    if not isinstance(fecha, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", fecha):
        raise ValueError("Seleccioná una fecha válida")
    for hora in (desde, hasta):
        if not isinstance(hora, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", hora):
            raise ValueError("Seleccioná las dos horas")
    inicio = datetime.strptime(fecha + " " + desde, "%Y-%m-%d %H:%M").replace(tzinfo=ZONA)
    fin = datetime.strptime(fecha + " " + hasta, "%Y-%m-%d %H:%M").replace(tzinfo=ZONA)
    if fin == inicio and desde != "00:00":
        raise ValueError("Las horas de inicio y fin deben ser distintas")
    # 00:00 a 00:00 representa el día completo; el resto mantiene
    # el comportamiento del intervalo personalizado anterior.
    if fin <= inicio:
        fin += timedelta(days=1)
    return inicio.astimezone(timezone.utc), fin.astimezone(timezone.utc)


def intervalo_personalizado_solicitud():
    return rango_personalizado(request.args.get("fecha"), request.args.get("desde"), request.args.get("hasta"))


def consultar_periodo_publico(periodo, rango=None):
    """Última hora, últimas 24 h o un intervalo histórico (hora argentina)."""
    if rango is not None:
        return consultar_ventanas(rango=rango, maximo=None)
    if periodo in ("1h", "24h"):
        return consultar_ventanas(horas=1 if periodo == "1h" else 24)
    raise ValueError("Período inválido")


# ============================================================
# API PUBLICA - PRUEBAS
# ============================================================

@app.route("/api/pruebas")
def api_pruebas():

    periodo = request.args.get(
        "periodo",
        "24h"
    )

    fecha = request.args.get(
        "fecha"
    )

    try:
        rango = _rango_periodo_pruebas(periodo, fecha, horas_completas=True)
        iniciadas = consultar_pruebas_iniciadas(*rango) if rango else []
        pruebas, _ = agrupar_horas(iniciadas)
        registros = [v for _, ventanas in iniciadas for v in ventanas]

        return jsonify({
            "estado": "OK",
            "pruebas": pruebas,
            "total_pruebas": len(pruebas),
            "total_horas": len(pruebas),
            "total_pruebas_individuales": len({
                str(r["prueba_id"]) for r in registros
                if r.get("prueba_id") is not None
            }),
            "total_ventanas": len(registros)
        })

    except ValueError:

        return jsonify({
            "error": "Fecha inválida"
        }), 400

    except (
        requests.RequestException,
        RuntimeError
    ):

        app.logger.exception(
            "Error consultando pruebas"
        )

        return jsonify({
            "error": "Error de consulta"
        }), 502


# ============================================================
# API PUBLICA - RESUMEN POR DIA CALENDARIO
# ============================================================

def consultar_resumen_todos_los_dias():
    """Histórico diario independiente del selector público y del modo.

    Consultar sólo columnas necesarias para el resumen, no las 19
    características. Cada prueba se asigna a su día de inicio, igual
    que en la descarga diaria; las filas antiguas sin ID conservan su fecha.
    """
    padres = {str(p["id"]): p for p in _filas_pruebas_paginadas("pruebas", {
        "select": "id,fecha_inicio_adquisicion,inicio_bloque_1_utc"
    })}
    por_prueba = {}
    por_dia = {}
    for v in _filas_pruebas_paginadas("ventanas", {
        "select": "id,prueba_id,fecha_adquisicion,fecha,comportamiento"
    }):
        pid = v.get("prueba_id")
        if pid is not None:
            por_prueba.setdefault(str(pid), []).append(v)
        else:
            instante = interpretar_fecha(fecha_actividad(v))
            if instante is not None:
                dia = instante.astimezone(ZONA).date().isoformat()
                por_dia.setdefault(dia, []).append(v)
    for pid, ventanas in por_prueba.items():
        instante = _inicio_real_prueba(padres.get(pid, {}), ventanas)
        if instante is not None:
            dia = instante.astimezone(ZONA).date().isoformat()
            por_dia.setdefault(dia, []).extend(ventanas)
    return por_dia


@app.route("/api/pruebas/dias")
def api_pruebas_dias():
    periodo = request.args.get("periodo", "24h")
    try:
        resumen = []
        por_dia = {}
        if periodo == "todos":
            por_dia = consultar_resumen_todos_los_dias()
        elif periodo == "personalizado":
            rango = intervalo_personalizado_solicitud()
            for v in consultar_periodo_publico(periodo, rango):
                instante = interpretar_fecha(fecha_actividad(v))
                if instante is not None:
                    dia = instante.astimezone(ZONA).date().isoformat()
                    por_dia.setdefault(dia, []).append(v)
        elif periodo in ("1h", "24h", "ultima"):
            # Las descargas diarias también conservan cada prueba en su día de inicio.
            rango = _rango_periodo_pruebas(periodo)
            if not rango:
                return jsonify({"estado": "OK", "dias": resumen})
            inicio, fin = rango
            primer_dia = inicio.astimezone(ZONA).date()
            ultimo_dia = (fin.astimezone(ZONA) - timedelta(microseconds=1)).date()
            desde, _ = rango_dia(primer_dia.isoformat())
            _, hasta = rango_dia(ultimo_dia.isoformat())
            iniciadas = consultar_pruebas_iniciadas(desde, hasta)
            dias = {t.astimezone(ZONA).date().isoformat() for t, _ in iniciadas
                    if inicio <= t < fin}
            for t, ventanas in iniciadas:
                dia = t.astimezone(ZONA).date().isoformat()
                if dia in dias:
                    por_dia.setdefault(dia, []).extend(ventanas)
        else:
            raise ValueError("Período inválido")
        for dia, ventanas in sorted(por_dia.items(), reverse=True):
            ids = {str(v["prueba_id"]) for v in ventanas if v.get("prueba_id") is not None}
            conteos = Counter()
            for v in ventanas:
                try:
                    clase = int(v.get("comportamiento"))
                except (TypeError, ValueError):
                    continue
                if 0 <= clase < len(NOMBRES):
                    conteos[clase] += 1
            dominante = conteos.most_common(1)[0][0] if conteos else None
            resumen.append({
                "fecha": dia,
                "fecha_local": datetime.strptime(dia, "%Y-%m-%d").strftime("%d/%m/%Y"),
                "cantidad_pruebas": len(ids),
                "cantidad": len(ventanas),
                "comportamiento": NOMBRES[dominante] if dominante is not None else "--"
            })
        return jsonify({"estado": "OK", "dias": resumen})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except (requests.RequestException, RuntimeError):
        app.logger.exception("Error consultando resumen diario")
        return jsonify({"error": "Error de consulta"}), 502


# ============================================================
# API PUBLICA - DATOS GENERALES
# ============================================================

@app.route("/api/datos")
def obtener_datos():

    periodo = request.args.get(
        "periodo",
        "24h"
    )

    try:
        dia_consultado = None
        rango = None
        if periodo == "personalizado":
            rango = intervalo_personalizado_solicitud()
        elif periodo == "ultima":
            # La carga inicial usa el mismo filtro que el Histórico visible.
            instante = fecha_mas_reciente()
            if instante is None:
                return jsonify({"feeds": [], "total": 0, "origen": "supabase", "dia_consultado": None})
            dia_consultado = instante.astimezone(ZONA).date().isoformat()
            rango = rango_dia(dia_consultado)
        registros = consultar_periodo_publico(periodo, rango)

        feeds = []

        # Se mantienen las ventanas para los graficos de actividad.
        # Las posiciones GPS nuevas se guardan en otra tabla.
        fechas_por_bloque = {}
        pruebas_ids = set()

        for registro in reversed(registros):
            prueba_id = registro.get("prueba_id")
            numero = registro.get("numero_ventana")
            bloque = registro.get("numero_bloque")
            if bloque is None and numero is not None:
                bloque = (int(numero) - 1) // 50 + 1

            if prueba_id is not None:
                pruebas_ids.add(str(prueba_id))
                if bloque is not None and fecha_actividad(registro):
                    clave = (str(prueba_id), int(bloque))
                    fecha_previa = fechas_por_bloque.get(clave)
                    fecha_efectiva = fecha_actividad(registro)
                    if fecha_previa is None or fecha_efectiva < fecha_previa:
                        fechas_por_bloque[clave] = fecha_efectiva

            feeds.append({
                "created_at": fecha_actividad(registro),
                "fecha_adquisicion": registro.get("fecha_adquisicion"),
                "fecha_adquisicion_estimada": registro.get("fecha_adquisicion_estimada") is True,
                "field1": registro.get("comportamiento"),
                "field2": registro.get("latitud"),
                "field3": registro.get("longitud"),
                "hdop": registro.get("hdop"),
                "numero_ventana": numero,
                "prueba_id": prueba_id,
                "bloque": bloque
            })

        if rango is not None:
            # Consultar por la hora GNSS real, aun si no hay ventanas IMU en el intervalo.
            # No atribuir una hora ficticia a posiciones GPS antiguas sin fecha_gps.
            inicio_gps, fin_gps = rango
            filtros_gps = {
                "select": "prueba_id,bloque,muestra,latitud,longitud,hdop,fecha_gps",
                "and": f"(fecha_gps.gte.{inicio_gps.isoformat()},fecha_gps.lt.{fin_gps.isoformat()})",
                "order": "prueba_id.asc,bloque.asc,muestra.asc",
                "limit": 1000
            }
            offset = 0
            while True:
                posiciones = supabase_get("posiciones_gps", dict(filtros_gps, offset=offset))
                for posicion in posiciones:
                    lat, lon = posicion.get("latitud"), posicion.get("longitud")
                    instante = interpretar_fecha(posicion.get("fecha_gps"))
                    if lat is None or lon is None or instante is None or not inicio_gps <= instante < fin_gps:
                        continue
                    feeds.append({
                        "created_at": posicion["fecha_gps"],
                        "fecha_gps": posicion["fecha_gps"],
                        "field1": None, "field2": lat, "field3": lon,
                        "hdop": posicion.get("hdop"), "numero_ventana": None,
                        "prueba_id": posicion.get("prueba_id"), "bloque": posicion.get("bloque")
                    })
                if len(posiciones) < 1000:
                    break
                offset += len(posiciones)
            # Una selección parcial no debe convertir una prueba moderna en legado.
            maximos = {}
            ids = sorted(pruebas_ids)
            for i in range(0, len(ids), 40):
                lote = ids[i:i+40]
                for v in _filas_pruebas_paginadas("ventanas", {
                    "select": "id,prueba_id,numero_ventana",
                    "prueba_id": "in.(" + ",".join(lote) + ")"
                }):
                    pid = str(v["prueba_id"])
                    maximos[pid] = max(maximos.get(pid, 0), int(v.get("numero_ventana") or 0))
            for r in feeds:
                if r.get("field1") is not None:
                    r["prueba_max_ventana"] = maximos.get(str(r.get("prueba_id")), 0)
        else:
            # Consultar GPS por prueba, en lotes para evitar URLs largas.
            # created_at ahora prioriza adquisición, manteniendo recepción en
            # el histórico sin fecha IMU conocida; fecha_gps es la hora GNSS real.
            # Para pruebas antiguas fecha_gps permanece NULL: no inventar horarios.
            ids = sorted(pruebas_ids)
            for inicio in range(0, len(ids), 40):
                lote = ids[inicio:inicio + 40]
                posiciones = supabase_get("posiciones_gps", {
                    "select": "prueba_id,bloque,muestra,latitud,longitud,hdop,fecha_gps",
                    "prueba_id": "in.(" + ",".join(lote) + ")",
                    "order": "prueba_id.asc,bloque.asc,muestra.asc",
                    "limit": 1000
                })

                for posicion in posiciones:
                    lat = posicion.get("latitud")
                    lon = posicion.get("longitud")
                    if lat is None or lon is None:
                        continue

                    clave = (str(posicion["prueba_id"]), int(posicion["bloque"]))
                    fecha_gps = fechas_por_bloque.get(clave)
                    if fecha_gps is None:
                        continue

                    feeds.append({
                        "created_at": fecha_gps,
                        "fecha_gps": posicion.get("fecha_gps"),
                        "field1": None,
                        "field2": lat,
                        "field3": lon,
                        "hdop": posicion.get("hdop"),
                        "numero_ventana": None,
                        "prueba_id": posicion.get("prueba_id"),
                        "bloque": posicion.get("bloque")
                    })

        # El popup muestra el inicio real de la prueba y la hora GNSS por separado.
        # Consultar los padres de los puntos visibles, incluso en un intervalo
        # personalizado con GPS pero sin ventanas IMU de esa prueba.
        gps_feeds = [r for r in feeds if r.get("field2") is not None
                     and r.get("field3") is not None]
        ids_gps = sorted({str(r["prueba_id"]) for r in gps_feeds
                          if r.get("prueba_id") is not None})
        inicios_prueba = {}
        for i in range(0, len(ids_gps), 50):
            lote = ids_gps[i:i+50]
            for padre in _filas_pruebas_paginadas("pruebas", {
                "select": "id,fecha_inicio_adquisicion",
                "id": "in.(" + ",".join(lote) + ")"
            }):
                inicios_prueba[str(padre["id"])] = padre.get("fecha_inicio_adquisicion")
        for r in gps_feeds:
            r["fecha_inicio_adquisicion"] = inicios_prueba.get(str(r.get("prueba_id")))

        feeds.sort(key=lambda r: r.get("created_at") or "")

        # No se publican aquí las 19 características.

        return jsonify({
            "feeds": feeds,
            "total": len(feeds),
            "origen": "supabase",
            "dia_consultado": dia_consultado
        })

    except ValueError as error:

        return jsonify({
            "error": str(error) if periodo == "personalizado" else "Fecha inválida"
        }), 400

    except (
        requests.RequestException,
        RuntimeError
    ):

        app.logger.exception(
            "Error consultando datos"
        )

        return jsonify({
            "error": "Error de consulta"
        }), 502


# ============================================================
# GENERACION CSV
# ============================================================

def consultar_gps_exportacion(registros, rango=None, incluir_pruebas=True):
    """Recupera GPS por prueba y/o por fecha GNSS, sin truncar ni duplicar."""
    columnas = (
        "prueba_id,bloque,muestra,latitud,longitud,hdop,"
        "satelites,criterio_degradado,tiempo_ms,fecha_gps"
    )
    posiciones = {}

    def recuperar(filtros):
        offset = 0
        while True:
            lote = supabase_get("posiciones_gps", {
                "select": columnas,
                "order": "prueba_id.asc,bloque.asc,muestra.asc",
                "limit": 1000,
                "offset": offset,
                **filtros
            })
            for gps in lote:
                if gps.get("latitud") is None or gps.get("longitud") is None:
                    continue
                clave = (str(gps["prueba_id"]), gps["bloque"], gps["muestra"])
                posiciones[clave] = gps
            if len(lote) < 1000:
                break
            offset += len(lote)

    if incluir_pruebas:
        ids = sorted({str(r["prueba_id"]) for r in registros
                      if r.get("prueba_id") is not None
                      and str(r["prueba_id"]).isdecimal()}, key=int)
        for i in range(0, len(ids), 40):
            recuperar({"prueba_id": "in.(" + ",".join(ids[i:i+40]) + ")"})

    # Traer también las posiciones adquiridas en el período, aunque no haya
    # ventanas IMU correspondientes o la prueba haya comenzado antes.
    if rango is not None:
        inicio, fin = rango
        t0 = inicio.astimezone(timezone.utc).isoformat()
        t1 = fin.astimezone(timezone.utc).isoformat()
        recuperar({"and": f"(fecha_gps.gte.{t0},fecha_gps.lt.{t1})"})

    return sorted(posiciones.values(), key=lambda g: (
        interpretar_fecha(g.get("fecha_gps")) or datetime.max.replace(tzinfo=timezone.utc),
        int(g["prueba_id"]), int(g["bloque"]), int(g["muestra"])
    ))


def generar_csv(registros, nombre_archivo, posiciones_gps=None):

    salida = io.StringIO()

    columnas = [
        "FECHA",
        "FECHA_RECEPCION",
        "FECHA_ESTIMADA",
        "PRUEBA_ID",
        "NUM_VENTANA",
        "CLASE_ID",
        "CLASE_NOMBRE",
        "LATITUD",
        "LONGITUD",
        "HDOP"
    ] + CARACTERISTICAS + [
        "TIPO_REGISTRO", "FECHA_GPS", "BLOQUE", "MUESTRA_GPS",
        "SATELITES", "CRITERIO_DEGRADADO", "TIEMPO_GPS_MS"
    ]

    escritor = csv.DictWriter(salida, fieldnames=columnas)
    escritor.writeheader()

    # Preservar las ventanas y sus características tal como se exportaban.
    for registro in registros:
        clase = registro.get("comportamiento")
        try:
            clase_int = int(clase)
        except (ValueError, TypeError):
            clase_int = -1

        fila = {
            "TIPO_REGISTRO": "VENTANA",
            "FECHA": fecha_actividad(registro),
            "FECHA_RECEPCION": registro.get("fecha"),
            "FECHA_ESTIMADA": registro.get("fecha_adquisicion_estimada") is True,
            "PRUEBA_ID": registro.get("prueba_id"),
            "NUM_VENTANA": registro.get("numero_ventana"),
            "CLASE_ID": clase,
            "CLASE_NOMBRE": NOMBRES[clase_int] if 0 <= clase_int < 6 else "",
            "LATITUD": registro.get("latitud"),
            "LONGITUD": registro.get("longitud"),
            "HDOP": registro.get("hdop"),
            "BLOQUE": registro.get("numero_bloque")
        }

        for i, nombre in enumerate(CARACTERISTICAS, 1):
            fila[nombre] = registro.get(f"caracteristica_{i:02d}")

        escritor.writerow(fila)

    # El GPS tiene su propia hora GNSS y no corresponde a una ventana IMU.
    # Si una prueba antigua no tiene fecha_gps, dejarla vacía: no inventar hora.
    for gps in posiciones_gps or []:
        fecha_gps = gps.get("fecha_gps")
        escritor.writerow({
            "TIPO_REGISTRO": "GPS",
            "FECHA": fecha_gps,
            "FECHA_GPS": fecha_gps,
            "FECHA_ESTIMADA": False if fecha_gps else None,
            "PRUEBA_ID": gps.get("prueba_id"),
            "BLOQUE": gps.get("bloque"),
            "MUESTRA_GPS": gps.get("muestra"),
            "LATITUD": gps.get("latitud"),
            "LONGITUD": gps.get("longitud"),
            "HDOP": gps.get("hdop"),
            "SATELITES": gps.get("satelites"),
            "CRITERIO_DEGRADADO": gps.get("criterio_degradado"),
            "TIEMPO_GPS_MS": gps.get("tiempo_ms")
        })

    return Response(
        "\ufeff" + salida.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{nombre_archivo}"',
            "Cache-Control": "no-store"
        }
    )


# ============================================================
# DESCARGA CSV - UNA PRUEBA
# ============================================================

@app.route("/api/prueba/<prueba_id>/csv")
def descargar_prueba(prueba_id):

    try:

        if prueba_id.startswith("anterior_"):

            registros = consultar_ventanas(
                maximo=10000
            )

            _, grupos = agrupar_pruebas(
                registros
            )

            ventanas = grupos.get(
                prueba_id,
                []
            )

        else:

            if not prueba_id.isdecimal() or int(prueba_id) < 1:
                return jsonify({
                    "error": "Identificador inválido"
                }), 400

            ventanas = consultar_ventanas(
                prueba_id=prueba_id
            )

        if not ventanas:

            return jsonify({
                "error": "Prueba no encontrada"
            }), 404

        ventanas.sort(
            key=lambda r: (
                int(
                    r.get("numero_ventana")
                    or 0
                )
            )
        )

        return generar_csv(
            ventanas,
            f"prueba_{prueba_id}.csv",
            consultar_gps_exportacion(ventanas)
        )

    except (
        requests.RequestException,
        RuntimeError
    ):

        return jsonify({
            "error": "Error de consulta"
        }), 502


# ============================================================
# DESCARGA CSV DE UNA HORA
# ============================================================

@app.route("/api/hora/<clave>/csv")
def descargar_hora(clave):
    try:
        inicio = inicio_de_hora(clave)
        registros = consultar_hora(clave)
        posiciones = consultar_gps_exportacion(
            registros, rango=(inicio, inicio + timedelta(hours=1))
        )
        if not registros and not posiciones:
            return jsonify({"error": "No hay registros en esa hora"}), 404
        return generar_csv(registros, f"registros_{inicio:%Y-%m-%d_%H}h.csv", posiciones)
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    except (requests.RequestException, RuntimeError):
        app.logger.exception("Error descargando hora %s", clave)
        return jsonify({"error": "Error de consulta"}), 502


# ============================================================
# DESCARGA CSV - DIA COMPLETO
# ============================================================

@app.route("/api/pruebas/intervalo.csv")
def descargar_intervalo():
    try:
        inicio, fin = intervalo_personalizado_solicitud()
        dia = request.args.get("dia")
        if dia:
            inicio_dia, fin_dia = rango_dia(dia)
            inicio, fin = max(inicio, inicio_dia), min(fin, fin_dia)
            if inicio >= fin:
                raise ValueError("Día fuera del intervalo")
        registros = consultar_ventanas(rango=(inicio, fin), maximo=None)
        registros.reverse()
        posiciones = consultar_gps_exportacion(registros, rango=(inicio, fin), incluir_pruebas=False)
        return generar_csv(registros, f"registros_{inicio.astimezone(ZONA):%Y%m%d_%H%M}_{fin.astimezone(ZONA):%Y%m%d_%H%M}.csv", posiciones)
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    except (requests.RequestException, RuntimeError):
        app.logger.exception("Error descargando intervalo")
        return jsonify({"error": "Error de consulta"}), 502


@app.route("/api/pruebas/dia.csv")
def descargar_dia():

    fecha = request.args.get(
        "fecha",
        ""
    )

    try:

        inicio, fin = rango_dia(fecha)
        registros = [v for _, ventanas in consultar_pruebas_iniciadas(inicio, fin)
                     for v in ventanas]

        return generar_csv(
            registros,
            f"pruebas_{fecha}.csv",
            consultar_gps_exportacion(registros, rango=(inicio, fin))
        )

    except ValueError:

        return jsonify({
            "error": "Fecha inválida"
        }), 400

    except (
        requests.RequestException,
        RuntimeError
    ):

        return jsonify({
            "error": "Error de consulta"
        }), 502


# ============================================================
# DESCARGA ANTERIOR - COMPATIBILIDAD
# ============================================================

@app.route("/api/registros.csv")
def descargar_csv():

    try:

        registros = consultar_ventanas(
            maximo=10000
        )

        return generar_csv(
            registros,
            "ventanas_registradas.csv",
            consultar_gps_exportacion(registros)
        )

    except (
        requests.RequestException,
        RuntimeError
    ):

        return jsonify({
            "error": "Error de consulta"
        }), 502


# ============================================================
# ESTADO DEL SISTEMA
# ============================================================

@app.route("/api/estado")
def estado():

    return jsonify({
        "sistema": "Monitoreo Caprino",
        "estado": "activo",
        "almacenamiento": "Supabase",
        "configurado": bool(
            SUPABASE_URL
            and SUPABASE_KEY
        )
    })


# ============================================================
# API LEGADA - CONSULTAR COMANDO (COMPATIBILIDAD)
# La orden tipo "detener" se entrega con valor null.
# La Heltec debe conservarla hasta que la T-Beam confirme la
# detención al finalizar la transmisión de las 10 ventanas.
# ============================================================

@app.route(
    "/api/collar/comando",
    methods=["GET"]
)
def collar_consultar_comando():

    if not token_valido():

        return jsonify({
            "error": "No autorizado"
        }), 403

    try:

        dispositivo = consultar_dispositivo()

        if not dispositivo:

            return jsonify({
                "error": (
                    "Dispositivo no encontrado"
                )
            }), 404

        pendientes = supabase_get(
            "comandos",
            {
                "select": "*",
                "dispositivo_id": (
                    f"eq.{dispositivo['id']}"
                ),
                "estado": "eq.pendiente",
                "order": "id.asc",
                "limit": 1
            }
        )

        if not pendientes:

            return jsonify({
                "estado": "sin_comandos",
                "comando": None
            })

        comando = pendientes[0]

        return jsonify({
            "estado": "pendiente",
            "dispositivo": DISPOSITIVO,
            "comando": {
                "id": comando["id"],
                "tipo": comando["tipo"],
                "valor": comando["valor"]
            }
        })

    except (
        requests.RequestException,
        RuntimeError
    ):

        app.logger.exception(
            "Error consultando comando"
        )

        return jsonify({
            "error": "Error de Supabase"
        }), 502


# ============================================================
# API LEGADA - CONFIRMAR COMANDO (COMPATIBILIDAD)
# ============================================================

@app.route(
    "/api/collar/confirmar",
    methods=["POST"]
)
def collar_confirmar_comando():

    if not token_valido():

        return jsonify({
            "error": "No autorizado"
        }), 403

    datos = request.get_json(
        silent=True
    )

    if not isinstance(datos, dict):

        return jsonify({
            "error": "JSON inválido"
        }), 400

    comando_id = datos.get(
        "comando_id"
    )

    confirmado = datos.get(
        "confirmado"
    )

    if (
        isinstance(comando_id, bool)
        or not isinstance(comando_id, int)
        or comando_id < 1
    ):

        return jsonify({
            "error": (
                "ID de comando inválido"
            )
        }), 400

    if confirmado is not True:

        return jsonify({
            "error": (
                "Falta confirmación de la T-Beam"
            )
        }), 400

    try:

        dispositivo = consultar_dispositivo()

        if not dispositivo:

            return jsonify({
                "error": (
                    "Dispositivo no encontrado"
                )
            }), 404

        resultados = supabase_get(
            "comandos",
            {
                "select": "*",
                "id": f"eq.{comando_id}",
                "dispositivo_id": (
                    f"eq.{dispositivo['id']}"
                ),
                "limit": 1
            }
        )

        if not resultados:

            return jsonify({
                "error": "Comando no encontrado"
            }), 404

        comando = resultados[0]

        if comando["estado"] == "confirmado":

            return jsonify({
                "estado": "OK",
                "comando_id": comando_id,
                "resultado": "ya_confirmado"
            })

        if comando["estado"] != "pendiente":

            return jsonify({
                "error": (
                    "El comando no está pendiente"
                )
            }), 409

        ahora = fecha_utc()

        actualizados = supabase_patch(
            "comandos",
            {
                "id": f"eq.{comando_id}",
                "dispositivo_id": (
                    f"eq.{dispositivo['id']}"
                ),
                "estado": "eq.pendiente"
            },
            {
                "estado": "confirmado",
                "fecha_envio": ahora,
                "fecha_confirmacion": ahora
            }
        )

        if not actualizados:

            return jsonify({
                "error": (
                    "El comando ya cambió de estado"
                )
            }), 409

        if comando["tipo"] in ("cambiar_modo", "nueva_prueba") and comando.get("valor") is not None:

            modo = comando["valor"]

            if modo not in (
                "usuario",
                "investigador"
            ):

                return jsonify({
                    "error": "Modo inválido"
                }), 409

            supabase_patch(
                "dispositivos",
                {
                    "id": (
                        f"eq.{dispositivo['id']}"
                    )
                },
                {
                    "modo_actual": modo
                }
            )

        supabase_patch(
            "dispositivos",
            {
                "id": (
                    f"eq.{dispositivo['id']}"
                )
            },
            {
                "ultima_comunicacion": ahora
            }
        )

        return jsonify({
            "estado": "OK",
            "comando_id": comando_id,
            "resultado": "confirmado"
        })

    except (
        requests.RequestException,
        RuntimeError
    ):

        app.logger.exception(
            "Error confirmando comando"
        )

        return jsonify({
            "error": "Error de Supabase"
        }), 502


# ============================================================
# ESTILOS COMPARTIDOS
# ============================================================

CSS = """:root {
    --fondo: #0b1424;
    --panel: #152338;
    --borde: #283a51;
    --texto: #f2f6fc;
    --suave: #9eafc3;
    --azul: #69bdf2;
}
* {
    box-sizing: border-box;
}
body {
    margin: 0;
    background: var(--fondo);
    color: var(--texto);
    font-family: Arial, sans-serif;
}
header {
    background: #101c2e;
    border-bottom: 1px solid var(--borde);
    padding: 26px 15px;
    text-align: center;
}
header img {
    max-width: 80px;
    max-height: 90px;
    object-fit: contain;
}
h1 {
    margin: 14px 0;
}
h2 {
    margin-top: 0;
}
main {
    max-width: 1150px;
    margin: auto;
    padding: 25px 15px;
}
.tarjeta {
    background: var(--panel);
    border: 1px solid var(--borde);
    border-radius: 14px;
    padding: 22px;
    margin-bottom: 20px;
}
.grilla {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 18px;
}
.valor {
    color: var(--azul);
    font-size: 26px;
    font-weight: bold;
    overflow-wrap: anywhere;
}
.suave {
    color: var(--suave);
}
a {
    color: var(--azul);
}
button,
select,
input {
    padding: 11px;
    border-radius: 8px;
    border: 1px solid #4385b4;
    font-size: 14px;
}
button {
    background: #254d70;
    color: white;
    cursor: pointer;
}
button:hover {
    background: #32658e;
}
button.peligro {
    background: #743e42;
}
.controles {
    display: flex;
    gap: 10px;
    flex-wrap: wrap;
    align-items: center;
}
.tabla {
    overflow-x: auto;
}
a.descarga-dia {
    display: inline-block;
    padding: 10px 14px;
    border-radius: 8px;
    border: 1px solid #4385b4;
    background: #254d70;
    color: white;
    text-decoration: none;
    font-size: 14px;
}
a.descarga-dia:hover {
    background: #32658e;
}
/* Barra horizontal duplicada encima de la tabla de detalle de hora. */
.barra-superior-detalle {
    overflow-x: auto;
    overflow-y: hidden;
    height: 17px;
    margin-top: 12px;
    margin-bottom: 4px;
}
.barra-superior-detalle > div {
    height: 1px;
}
table {
    width: 100%;
    border-collapse: collapse;
}
th,
td {
    padding: 12px 9px;
    border-bottom: 1px solid var(--borde);
    text-align: left;
    white-space: nowrap;
}
th {
    color: #cbd5e1;
    font-size: 13px;
}
td {
    font-size: 14px;
}
.acciones {
    display: flex;
    align-items: center;
    gap: 12px;
    flex-wrap: wrap;
}
#mapaTrayecto {
    width: 100%;
    height: 450px;
    border-radius: 10px;
}
.contenedor-mapa-trayecto {
    position: relative;
}
.mapa-google {
    display: none;
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    z-index: 400;
    border-radius: 10px;
    overflow: hidden;
}
/* El popup de Google y el de Leaflet tienen fondo blanco. */
.pip-popup-gps {
    color: #172334;
    background: #ffffff;
    min-width: 190px;
    font: 14px/1.5 Arial, sans-serif;
}
.pip-popup-gps b { color: #172334; font-weight: 700; }
button.mapa-fuente-activa {
    background: #3684b5;
    border-color: #a5d8fa;
    box-shadow: inset 0 0 0 1px #a5d8fa;
}
.estado-fuente-mapa {
    display: block;
    min-height: 18px;
    margin: 8px 0 0;
    font-size: 12px;
}
.contenedor-mapa-trayecto {
    position: relative;
}
.escala-tiempo-trayecto {
    position: absolute;
    z-index: 500;
    top: 12px;
    right: 12px;
    padding: 10px 11px;
    background: rgba(12, 23, 40, 0.88);
    border: 1px solid #50627a;
    border-radius: 9px;
    color: white;
    pointer-events: none;
    font-size: 14px;
    box-shadow: 0 2px 9px rgba(0, 0, 0, 0.22);
}
.titulo-escala-trayecto {
    text-align: center;
    font-weight: 700;
    margin-bottom: 7px;
}
.cuerpo-escala-trayecto {
    display: flex;
    align-items: stretch;
    gap: 7px;
}
.barra-escala-trayecto {
    height: 160px;
    width: 14px;
    border: 1px solid #dce6f2;
    border-radius: 3px;
    background: linear-gradient(to bottom,
        #f0f921 0%, #f89540 25%, #cc4778 50%,
        #7e03a8 75%, #0d0887 100%);
}
.etiquetas-escala-trayecto {
    height: 160px;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
    white-space: nowrap;
    font-variant-numeric: tabular-nums;
}
.aviso-hora-faltante {
    margin-top: 7px;
    padding-top: 5px;
    border-top: 1px solid #50627a;
    font-size: 14px;
}
#sinDatosTrayecto {
    margin-top: 12px;
    color: var(--suave);
}
/* Resumen de análisis, coherente con el panel del PIP. */
.analisis-grilla {
    display: grid;
    grid-template-columns: minmax(0, 1.35fr) minmax(0, 1fr) minmax(0, 1fr);
    gap: 14px;
}
.analisis-panel {
    border: 1px solid var(--borde);
    border-radius: 10px;
    background: #102034;
    padding: 16px;
    min-width: 0;
}
.analisis-panel h3 { margin: 0 0 12px; font-size: 16px; }
.analisis-dato {
    color: var(--azul);
    font-size: 26px;
    font-weight: bold;
    margin: 6px 0 10px;
    overflow-wrap: anywhere;
}
.analisis-fila-actividad { margin-bottom: 13px; }
.analisis-fila-etiqueta {
    display: flex;
    justify-content: space-between;
    gap: 8px;
    align-items: baseline;
    margin-bottom: 5px;
    font-size: 13px;
}
.analisis-fila-etiqueta span:last-child {
    white-space: nowrap;
    color: #d5e5f2;
    font-variant-numeric: tabular-nums;
}
.analisis-barra-fondo {
    height: 10px;
    border-radius: 8px;
    overflow: hidden;
    background: #283a51;
}
.analisis-barra-relleno { height: 100%; border-radius: 8px; }
.analisis-transiciones {
    display: flex;
    flex-direction: column;
    gap: 8px;
}
.analisis-transicion {
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    gap: 10px;
    border-bottom: 1px solid var(--borde);
    padding-bottom: 7px;
    font-size: 13px;
}
.analisis-transicion strong { font-variant-numeric: tabular-nums; white-space: nowrap; }
@media(max-width: 850px) {
    .analisis-grilla { grid-template-columns: 1fr; }
}
#graficoActividad {
    max-height: 340px;
}


/* Fiabilidad de transmisión LoRa. */
#seccionFiabilidad .controles { display:flex; gap:10px; flex-wrap:wrap; align-items:center; }
.fiab-resumen { margin:16px 0; }
.fiab-indicador { background:#17283c; border:1px solid #344e68; border-radius:9px; padding:15px; min-width:0; }
.fiab-indicador span { display:block; font-size:16px; color:#dce8f4; margin-bottom:8px; }
.fiab-indicador strong { font-size:25px; font-variant-numeric:tabular-nums; }
.fiab-graficos { display:grid; grid-template-columns:minmax(0,1fr); gap:16px; margin:16px 0 0; }
.fiab-grafico { min-width:0; border:1px solid #30475e; border-radius:10px; padding:16px; }
.fiab-grafico h3 { margin:0 0 16px; font-size:18px; }
.fiab-barras { display:flex; flex-direction:column; gap:12px; }
.fiab-fila { display:grid; grid-template-columns:150px minmax(0,1fr) 68px; align-items:center; gap:12px; }
.fiab-etiqueta,.fiab-valor { font-size:16px; font-variant-numeric:tabular-nums; }
.fiab-pista { background:#24354b; height:24px; border-radius:5px; overflow:hidden; }
.fiab-relleno { height:100%; background:#3fa6df; border-radius:5px; }
.fiab-valor { text-align:right; }
.fiab-duracion { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:12px; }
#fiabMensaje { color:#ff9999; margin:12px 0; }
#fiabMensaje:empty { display:none; }
@media (max-width:700px) { .fiab-indicador strong { font-size:21px; } .fiab-fila { grid-template-columns:110px minmax(0,1fr) 55px; gap:7px; } .fiab-duracion { gap:8px; } .fiab-duracion .fiab-indicador { padding:10px; } }
@media (max-width:360px) { .fiab-duracion { grid-template-columns:1fr; } }

/* Ensayo de autonomía: panel independiente en Administración. */
.bat-grupo { display:flex; gap:11px; align-items:center; flex-wrap:wrap; }
.bat-archivo { max-width:100%; color:var(--texto, #d9e7f5); }
.bat-ensayos { margin-top:15px; }
.bat-resumen { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:12px; margin:16px 0; }
.bat-indicador { background:#17283c; border:1px solid #344e68; border-radius:9px; padding:13px; }
.bat-indicador .suave { display:block; font-size:12px; margin-bottom:6px; }
.bat-indicador strong { font-size:20px; }
.bat-graficos { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:16px; }
.bat-grafico { min-width:0; border:1px solid #30475e; border-radius:10px; padding:14px; }
.bat-grafico h3 { margin:0 0 10px; }
.bat-grafico .bat-lienzo { position:relative; min-width:0; }
.bat-grafico canvas { width:100%; height:290px; display:block; cursor:crosshair; touch-action:pan-y; }
.bat-tooltip { position:absolute; z-index:2; pointer-events:none; padding:9px 11px; border:1px solid #59738d; border-radius:7px; background:#101c2c; color:#eef6ff; font-size:14px; line-height:1.5; white-space:nowrap; box-shadow:0 3px 10px #0005; }
.bat-tooltip[hidden] { display:none; }
.bat-tooltip strong { display:block; font-size:15px; }
.bat-ensayos .acciones { display:flex; gap:8px; flex-wrap:wrap; }
#batMensaje { min-height:1.4em; }
#batMensaje:empty { display:none; }
@media (max-width:850px) { .bat-graficos { grid-template-columns:1fr; } }
@media (max-width:700px) { .bat-resumen { grid-template-columns:1fr; } .bat-grafico canvas { height:270px; } }

/* Línea temporal de Administración: cuatro tramos de 15 minutos por hora. */
.timeline-controles {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 10px;
    margin: 6px 0 18px;
}
#horaTimeline {
    max-width: 260px;
    padding: 9px 12px;
    border: 1px solid #395470;
    border-radius: 8px;
    background: #fff;
    color: #142337;
}
#timeline {
    display: flex;
    flex-direction: column;
    gap: 14px;
    width: 100%;
    min-width: 0;
}
.timeline-fila {
    min-width: 0;
}
.timeline-titulo-fila {
    font-size: 14px;
    color: #eaf1fa;
    font-weight: 600;
    margin-bottom: 6px;
    font-variant-numeric: tabular-nums;
}
.timeline-barra-resumen {
    display: flex;
    width: 100%;
    height: 28px;
    border-radius: 6px;
    overflow: hidden;
    background: transparent;
}
.timeline-cobertura {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 8px;
    margin: 0 0 5px;
}
.timeline-cobertura-item {
    min-width: 0;
    padding: 12px 10px;
    border: 1px solid #395470;
    border-radius: 8px;
    background: #14263e;
}
.timeline-cobertura-titulo {
    font-size: 13px;
    color: #d5e4f2;
    overflow-wrap: anywhere;
}
.timeline-cobertura-valor {
    color: #eaf1fa;
    font-size: clamp(18px, 2.5vw, 26px);
    font-weight: 700;
    font-variant-numeric: tabular-nums;
    margin-top: 4px;
}
.timeline-eje-hora {
    display: flex;
    justify-content: space-between;
    color: #d5e4f2;
    font-size: 12px;
    font-variant-numeric: tabular-nums;
    margin-top: 5px;
}
.timeline-segmento-resumen {
    min-width: 0;
    height: 100%;
}
.timeline-segmento-resumen:focus-visible {
    outline: 2px solid white;
    outline-offset: -2px;
}
.timeline-leyenda {
    display: flex;
    flex-wrap: wrap;
    gap: 9px 20px;
    margin-top: 19px;
}
.timeline-leyenda-item {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    font-size: 13px;
    color: #d5e4f2;
}
.timeline-leyenda-color {
    width: 11px;
    height: 11px;
    border-radius: 3px;
    display: inline-block;
}
.timeline-vacio { color: #a9c4de; font-size: 14px; }
@media (max-width: 600px) {
    .timeline-controles { gap: 8px; }
    #horaTimeline { max-width: 100%; }
}
.detalle {
    display: none;
    margin-top: 20px;
    padding: 16px;
    border: 1px solid var(--borde);
    border-radius: 10px;
}
footer {
    text-align: center;
    padding: 28px;
    border-top: 1px solid var(--borde);
    color: var(--suave);
}
footer img {
    width: 55px;
    display: block;
    margin: 14px auto 0;
}
@media(max-width: 700px) {
    .grilla {
        grid-template-columns: 1fr;
    }
    #mapaTrayecto {
        height: 350px;
    }
    .valor {
        font-size: 22px;
    }
    .tarjeta {
        padding: 16px;
    }
}
"""


# ============================================================
# HTML LOGIN ADMINISTRADOR
# ============================================================

HTML_LOGIN = """<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="UTF-8">
<meta name="viewport"
      content="width=device-width,initial-scale=1">
<title>Administración</title>
<style>
{{ css | safe }}
.login {
    max-width: 400px;
    margin: 8vh auto;
}
.login input {
    display: block;
    width: 100%;
    margin: 12px 0 18px;
}
.login button {
    width: 100%;
}
.error {
    color: #ff9999;
}
</style>
</head>
<body>
<main class="login">
<div class="tarjeta">
<div style="text-align:center">
<img
    src="{{ logo_unco }}"
    width="80"
    onerror="this.style.display='none'"
>
<h1>Administración</h1>
</div>
{% if error %}
<p class="error">{{ error }}</p>
{% endif %}
<form method="POST">
<label>Usuario</label>
<input
    name="usuario"
    autocomplete="username"
    required
>
<label>Contraseña</label>
<input
    name="contrasena"
    type="password"
    autocomplete="current-password"
    required
>
<button type="submit">
Iniciar sesión
</button>
</form>
<p style="text-align:center">
<a href="/">Volver al monitoreo</a>
</p>
</div>
</main>
</body>
</html>
"""


# ============================================================
# HTML PANEL ADMINISTRADOR
# ============================================================

HTML_ADMIN = """<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="UTF-8">
<meta name="viewport"
      content="width=device-width,initial-scale=1">
<title>Administración - Monitoreo Caprino</title>
<style>
{{ css | safe }}
</style>
</head>
<body>
<header>
<img
    src="{{ logo_unco }}"
    onerror="this.style.display='none'"
>
<h1>Administración del Sistema</h1>
<p>
<a href="/">Monitoreo</a>
&nbsp; | &nbsp;
<a href="/admin/logout">Cerrar sesión</a>
</p>
</header>
<main>
<div class="tarjeta">
<h2>Dispositivo</h2>
{% if dispositivo %}
<div class="grilla">
<div>
<p class="suave">Nombre</p>
<div class="valor">
{{ dispositivo.nombre }}
</div>
</div>
<div>
<p class="suave">Identificador</p>
<div class="valor">
{{ dispositivo.identificador }}
</div>
</div>
</div>
<p>
<strong>Modo actual:</strong>
{{ dispositivo.modo_actual }}
</p>
{% else %}
<p>No se encontró el dispositivo.</p>
{% endif %}
</div>
<div class="tarjeta">
<h2>Control del collar</h2>
<h3>Modo de funcionamiento</h3>
<div class="controles">
<button
    onclick="enviarComando('nueva_prueba','usuario')"
>
Modo usuario
</button>
<button
    onclick="enviarComando('nueva_prueba','investigador')"
>
Modo investigador
 </button>
<button class="peligro" onclick="enviarComando('detener',null)">
Detener collar
</button>
<button class="peligro" onclick="enviarComando('cancelar',null)">
Cancelar sistema (borrar datos locales)
</button>
</div>
<p id="mensaje"></p>
</div>
<div class="tarjeta">
<h2>Pruebas registradas</h2>
<div class="controles">
<select
    id="periodoAdmin"
    onchange="cambioPeriodoAdmin()"
>
<option value="1h">
Última hora
</option>
<option value="24h" selected>
Últimas 24 horas
</option>
<option value="historico">
Histórico
</option>
</select>
<input
    type="date"
    id="fechaAdmin"
    style="display:none"
    onchange="cargarPruebasAdmin()"
>
<button onclick="cargarPruebasAdmin()">
Actualizar
</button>
</div>
<p id="estadoPruebas" class="suave">
Consultando...
</p>
<div class="tabla">
<table>
<thead>
<tr>
<th>Hora de inicio (Argentina)</th>
<th>Pruebas</th>
<th>Ventanas</th>
<th>Comportamiento predominante</th>
<th>Acciones</th>
</tr>
</thead>
<tbody id="tablaPruebas"></tbody>
</table>
</div>
<div id="panelBorradoPruebas" class="detalle">
<h3 id="tituloPanelBorrado">Borrar datos</h3>
<div id="botonesBorradoPruebas" class="controles" style="margin-bottom:12px"></div>
<button onclick="cerrarPanelBorrado()">Cerrar</button>
</div>
<div id="detalle" class="detalle">
<h3 id="tituloDetalle">
Detalle de hora
</h3>
<p id="avisoDegradacionMemoria" hidden style="font-size:16px;font-weight:600"></p>
<div id="accionesDetallePruebas" class="controles" style="margin-bottom:12px"></div>
<button onclick="cerrarDetalle()">
Cerrar detalle
</button>
<div id="barraSuperiorDetalle" class="barra-superior-detalle">
    <div id="anchoBarraSuperiorDetalle"></div>
</div>
<div class="tabla" id="tablaDetalleInferior">
<table>
<thead id="cabeceraDetalle"></thead>
<tbody id="cuerpoDetalle"></tbody>
</table>
</div>
</div>
</div>

<div class="tarjeta">
<h2>Órdenes</h2>
<div class="controles">
<button onclick="actualizarComandos()">Actualizar</button>
<button class="peligro" onclick="limpiarHistorialComandos()">Limpiar historial confirmado</button>
</div>
<div class="tabla">
<table>
<thead>
<tr>
<th>ID</th>
<th>Orden</th>
<th>Valor</th>
<th>Estado</th>
<th>Fecha</th>
<th>Acciones</th>
</tr>
</thead>
<tbody id="tablaComandos">
{% for c in comandos %}
<tr>
<td>{{ c.id }}</td>
<td>{{ c.tipo }}</td>
<td>{{ c.valor or "-" }}</td>
<td>{{ c.estado }}</td>
<td>{{ fecha_local(c.fecha_creacion) }}</td>
<td>{% if c.estado == "confirmado" %}<button class="peligro" onclick="eliminarComando({{ c.id | tojson }})">Eliminar</button>{% else %}—{% endif %}</td>
</tr>
{% endfor %}
</tbody>
</table>
</div>
</div>
<div class="tarjeta" id="seccionFiabilidad">
<h2>Fiabilidad de transmisión LoRa</h2>
<div class="controles">
<select id="fiabPeriodo" aria-label="Período" onchange="cargarFiabilidad()">
<option value="todos" selected>Todo el período</option>
<option value="hoy">Hoy</option>
<option value="7">Últimos 7 días</option>
<option value="30">Últimos 30 días</option>
</select>
<select id="fiabModo" aria-label="Modo" onchange="cargarFiabilidad()">
<option value="todos" selected>Ambos modos</option>
<option value="1">Usuario</option>
<option value="2">Investigador</option>
</select>
<button type="button" onclick="cargarFiabilidad()">Actualizar</button>
<button type="button" onclick="descargarFiabilidadCSV()">Descargar CSV</button>
</div>
<p id="fiabMensaje" role="status"></p>
<div class="fiab-resumen">
<div class="fiab-indicador"><span>Pruebas analizadas</span><strong id="fiabCantidad">—</strong></div>
</div>
<div class="fiab-graficos">
<div class="fiab-grafico"><h3>Promedio de reintentos por prueba</h3><div class="fiab-barras" id="fiabBarras"></div></div>
<div class="fiab-grafico"><h3>Duración de transmisión</h3>
<div class="fiab-duracion">
<div class="fiab-indicador"><span>Mínima</span><strong id="fiabMinima">—</strong></div>
<div class="fiab-indicador"><span>Media</span><strong id="fiabMedia">—</strong></div>
<div class="fiab-indicador"><span>Máxima</span><strong id="fiabMaxima">—</strong></div>
</div>
</div>
</div>
</div>

<div class="tarjeta" id="seccionBateria">
<h2>Ensayo de autonomía</h2>
<div class="bat-grupo">
<button type="button" onclick="cargarEnsayosBateria()">Actualizar</button>
</div>
<p id="batMensaje" class="suave" role="status"></p>
<div class="tabla bat-ensayos">
<table>
<thead><tr><th>Fecha</th><th>Horas de uso</th><th>Acciones</th></tr></thead>
<tbody id="batTablaEnsayos"></tbody>
</table>
</div>
<div id="batResultado" style="display:none">
<div class="bat-resumen">
<div class="bat-indicador"><span class="suave">Voltaje inicial</span><strong id="batVoltajeInicial">—</strong></div>
<div class="bat-indicador"><span class="suave">Último voltaje</span><strong id="batVoltajeFinal">—</strong></div>
</div>
<div class="bat-graficos">
<div class="bat-grafico"><h3>Voltaje de batería</h3><div class="bat-lienzo"><canvas id="batGraficoVoltaje" aria-label="Voltaje de batería (V) frente a horas de uso (h)" tabindex="0" role="img"></canvas><div class="bat-tooltip" id="batGraficoVoltajeTooltip" role="status" hidden></div></div></div>
<div class="bat-grafico"><h3>Porcentaje de batería</h3><div class="bat-lienzo"><canvas id="batGraficoPorcentaje" aria-label="Porcentaje de batería (%) frente a horas de uso (h)" tabindex="0" role="img"></canvas><div class="bat-tooltip" id="batGraficoPorcentajeTooltip" role="status" hidden></div></div></div>
</div>
</div>
</div>
<div class="tarjeta" id="seccionAlcance">
<h2>Ensayos de alcance LoRa</h2>
<div class="bat-grupo">
<button type="button" onclick="cargarAlcance()">Actualizar</button>
<button type="button" onclick="document.getElementById('alcanceArchivo').click()">Importar registro TTGO</button>
<input type="file" id="alcanceArchivo" accept=".csv,text/csv" hidden>
</div>
<p id="alcanceMensaje" role="status" hidden></p>
<div class="tabla bat-ensayos"><table>
<thead><tr><th>Fecha</th><th>Distancia máxima registrada (m)</th><th>Acciones</th></tr></thead>
<tbody id="alcanceTabla"></tbody></table></div>
<div class="bat-graficos" id="alcanceGraficos" style="margin-top:16px;display:none" hidden>
<div class="bat-grafico"><h3>RSSI frente a distancia</h3><div id="alcanceRSSI"></div></div>
<div class="bat-grafico"><h3>Recepción frente a distancia</h3><div id="alcanceRecepcion"></div></div>
</div>
</div>
<div class="tarjeta" id="seccionTimelineAdmin">
<h2>Línea de tiempo de actividades</h2>
<div class="timeline-controles">
    <input type="date" id="fechaTimelineAdmin" aria-label="Fecha" onchange="cargarTimelineAdmin()">
    <select id="horaTimeline" aria-label="Hora a visualizar" onchange="renderizarTimeline()" disabled></select>
    <button type="button" onclick="cargarTimelineAdmin()">Actualizar</button>
</div>
<p id="mensajeTimelineAdmin" role="status" class="suave" style="margin:0"></p>
<div id="timeline" aria-label="Actividades por hora"></div>
<div id="leyendaTimeline" class="timeline-leyenda"></div>
</div>
</main>
<footer>
<div>
Diseño: Ignacio Valentín Dutsch Parada
</div>
<img
    src="{{ logo_boca }}"
    alt="Boca Juniors"
    onerror="this.style.display='none'"
>
</footer>
<script>
const csrfToken = {{ csrf_token | tojson }};

// ------------------------------------------------------------
// Fiabilidad de comunicación LoRa (STATS V1)
// ------------------------------------------------------------
let fiabSolicitud = 0;
const fiabFmt = (v, dec=0) => v == null ? "—" : Number(v).toLocaleString("es-AR", {minimumFractionDigits:dec, maximumFractionDigits:dec});
function fiabDibujarBarras(r) {
    const raiz = document.getElementById("fiabBarras");
    raiz.replaceChildren();
    const n=r.total_pruebas;
    const datos=[["ACK",n?r.reintentos_acks/n:null],["END",n?r.reintentos_end/n:null],
                 ["SAVED",r.muestras_saved?r.reintentos_saved/r.muestras_saved:null],["Reenvíos selectivos",n?r.reenvios_selectivos/n:null]];
    const max=Math.max(1,...datos.map(d=>d[1]||0));
    datos.forEach(([nombre,v])=>{
        const fila=document.createElement("div"); fila.className="fiab-fila";
        const etiqueta=document.createElement("span"); etiqueta.className="fiab-etiqueta"; etiqueta.textContent=nombre;
        const pista=document.createElement("div"); pista.className="fiab-pista";
        const barra=document.createElement("div"); barra.className="fiab-relleno"; barra.style.width=(v==null?0:100*v/max)+"%";
        pista.appendChild(barra);
        const valor=document.createElement("span"); valor.className="fiab-valor"; valor.textContent=fiabFmt(v,2);
        fila.append(etiqueta,pista,valor); raiz.appendChild(fila);
    });
}
function descargarFiabilidadCSV() {
    const params=new URLSearchParams({formato:"csv",limite:"todas",periodo:document.getElementById("fiabPeriodo").value,modo:document.getElementById("fiabModo").value});
    window.location.href="/admin/api/estadisticas_lora?"+params.toString();
}
async function cargarFiabilidad() {
    const turno=++fiabSolicitud;
    const mensaje=document.getElementById("fiabMensaje");
    const campos=["fiabCantidad","fiabMinima","fiabMedia","fiabMaxima"];
    const params=new URLSearchParams({limite:"todas",resumen:"1",periodo:document.getElementById("fiabPeriodo").value,modo:document.getElementById("fiabModo").value});
    const tiempo=ms=>ms==null?"—":fiabFmt(ms/1000,2)+" s";
    mensaje.textContent="";
    campos.forEach(id=>document.getElementById(id).textContent="—");
    document.getElementById("fiabBarras").replaceChildren();
    try {
        const res=await fetch("/admin/api/estadisticas_lora?"+params.toString(),{cache:"no-store"});
        const d=await res.json();
        if(turno!==fiabSolicitud)return;
        if(!res.ok)throw new Error(d.error||"Error consultando estadísticas");
        const r=d.resumen;
        const valores=[fiabFmt(r.total_pruebas),tiempo(r.duracion_min_ms),tiempo(r.duracion_media_ms),tiempo(r.duracion_max_ms)];
        campos.forEach((id,i)=>document.getElementById(id).textContent=valores[i]);
        fiabDibujarBarras(r);
    } catch(e) {
        if(turno!==fiabSolicitud)return;
        campos.forEach(id=>document.getElementById(id).textContent="—");
        document.getElementById("fiabBarras").replaceChildren();
        mensaje.textContent=e.message;
    }
}
cargarFiabilidad();
// ------------------------------------------------------------
// Ensayo de autonomía — datos recibidos automáticamente por LoRa
// ------------------------------------------------------------
let batEnsayoActual = null;
let batMuestrasActuales = [];

function batMensaje(texto, esError=false) {
    const el = document.getElementById("batMensaje");
    el.textContent = texto;
    el.style.color = esError ? "#ff9999" : "#a5cde9";
}
function batFechaArgentina(valor) {
    if (!valor) return "—";
    const d = new Date(valor);
    if (Number.isNaN(d.getTime())) return "—";
    return new Intl.DateTimeFormat("es-AR", {
        timeZone:"America/Argentina/Buenos_Aires",
        day:"2-digit", month:"2-digit", year:"numeric",
        hour:"2-digit", minute:"2-digit", hourCycle:"h23"
    }).format(d);
}
function batFormatoNumero(v, decimales=2) {
    if (v === null || v === undefined || !Number.isFinite(Number(v))) return "—";
    return Number(v).toLocaleString("es-AR", {
        minimumFractionDigits:decimales, maximumFractionDigits:decimales
    });
}
async function batPeticion(url, opciones={}) {
    const r = await fetch(url, {cache:"no-store", ...opciones});
    let data;
    try { data = await r.json(); }
    catch (_) { throw new Error("No se pudo leer la respuesta de Render."); }
    if (!r.ok) throw new Error(data.error || "Error consultando el ensayo.");
    return data;
}
async function cargarEnsayosBateria(abrirId=null) {
    try {
        const data = await batPeticion("/admin/api/bateria/ensayos");
        const tabla = document.getElementById("batTablaEnsayos");
        tabla.replaceChildren();
        const ensayos = data.ensayos || [];
        if (!ensayos.length) {
            const tr = document.createElement("tr");
            const td = document.createElement("td");
            td.colSpan = 3;
            td.textContent = "No hay ensayos de batería registrados.";
            tr.appendChild(td); tabla.appendChild(tr);
            document.getElementById("batResultado").style.display = "none";
            return;
        }
        ensayos.forEach(e => {
            const tr = document.createElement("tr");
            [batFechaArgentina(e.fecha_inicio_utc || e.fecha_importacion),
             batFormatoNumero(e.duracion_horas)].forEach(t => {
                const td = document.createElement("td");
                td.textContent = t; tr.appendChild(td);
            });
            const td = document.createElement("td");
            td.className = "acciones";
            const ver = document.createElement("button");
            ver.textContent = "Ver gráficos";
            ver.onclick = () => verEnsayoBateria(e.id);
            td.appendChild(ver);
            const descargar = document.createElement("button");
            descargar.type = "button";
            descargar.textContent = "Descargar CSV";
            descargar.onclick = () => { window.location.href = "/admin/api/bateria/ensayos/" + encodeURIComponent(e.id) + "/csv"; };
            td.appendChild(descargar);
            const eliminar = document.createElement("button");
            eliminar.className = "peligro";
            eliminar.textContent = "Eliminar";
            eliminar.onclick = () => eliminarEnsayoBateria(e.id, batFechaArgentina(e.fecha_inicio_utc || e.fecha_importacion));
            td.appendChild(eliminar);
            tr.appendChild(td); tabla.appendChild(tr);
        });
        // Abrir directamente el ensayo reciente, sin pasos de importación.
        const idMostrar = abrirId !== null ? abrirId :
            (batEnsayoActual && ensayos.some(e => Number(e.id) === Number(batEnsayoActual.id))
                ? batEnsayoActual.id : ensayos[0].id);
        await verEnsayoBateria(idMostrar);
    } catch (e) { batMensaje(e.message, true); }
}
async function verEnsayoBateria(id) {
    try {
        const data = await batPeticion("/admin/api/bateria/ensayos/" + encodeURIComponent(id));
        batEnsayoActual = data.ensayo;
        batMuestrasActuales = data.muestras || [];
        document.getElementById("batResultado").style.display = "block";
        const voltajes = batMuestrasActuales.map(m => m.voltaje_v).filter(v => v !== null && v !== undefined);
        document.getElementById("batVoltajeInicial").textContent = voltajes.length ? batFormatoNumero(voltajes[0], 3)+" V" : "—";
        document.getElementById("batVoltajeFinal").textContent = voltajes.length ? batFormatoNumero(voltajes[voltajes.length-1], 3)+" V" : "—";
        batDibujarGraficos();
    } catch (e) { batMensaje(e.message, true); }
}
async function eliminarEnsayoBateria(id, fecha) {
    if (!confirm("¿Eliminar el ensayo de batería del " + fecha + " de Supabase?")) return;
    try {
        await batPeticion("/admin/api/bateria/ensayos/" + encodeURIComponent(id), {
            method:"DELETE", headers:{"X-CSRF-Token":csrfToken}
        });
        if (batEnsayoActual && Number(batEnsayoActual.id) === Number(id)) {
            batEnsayoActual = null; batMuestrasActuales = [];
            document.getElementById("batResultado").style.display = "none";
        }
        batMensaje("Ensayo eliminado.");
        await cargarEnsayosBateria();
    } catch (e) { batMensaje(e.message, true); }
}
function batPasoEje(intervalo, divisiones) {
    const base = intervalo / divisiones;
    if (!Number.isFinite(base) || base <= 0) return 1;
    const potencia = Math.pow(10, Math.floor(Math.log10(base)));
    const normal = base / potencia;
    return ([1,2,2.5,5,10].find(v => v >= normal - 1e-9) || 10) * potencia;
}
function batDecimalesEje(paso) {
    for (let d=0; d<=6; d++) {
        const escala = Math.pow(10,d);
        if (Math.abs(paso*escala-Math.round(paso*escala))<1e-7) return d;
    }
    return 6;
}
function batDibujarLinea(idCanvas, campo, minimo, maximo, pasoY, unidad, color) {
    const canvas = document.getElementById(idCanvas);
    if (!canvas || !canvas.isConnected || !canvas.clientWidth) return;
    const tooltip = document.getElementById(idCanvas+"Tooltip");
    tooltip.hidden = true;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const w = canvas.clientWidth, h = canvas.clientHeight || 290;
    canvas.width = Math.round(w*dpr); canvas.height = Math.round(h*dpr);
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr,0,0,dpr,0,0);
    ctx.clearRect(0,0,w,h);
    const pad = {left:70,right:19,top:15,bottom:51};
    const pw = Math.max(1,w-pad.left-pad.right);
    const ph = Math.max(1,h-pad.top-pad.bottom);
    const filas = batMuestrasActuales.filter(m => m.horas_uso!==null && m.horas_uso!==undefined && Number.isFinite(Number(m.horas_uso)) && Number(m.horas_uso)>=0).slice().sort((a,b)=>Number(a.horas_uso)-Number(b.horas_uso));
    const valido = v => v!==null && v!==undefined && Number.isFinite(Number(v));
    const ultimoX = filas.reduce((max,m)=>Math.max(max,Number(m.horas_uso)),0);
    const pasoX = batPasoEje(Math.max(0.01,ultimoX),Math.max(2,Math.min(6,Math.floor(pw/65))));
    const nX = Math.max(1,Math.ceil(ultimoX/pasoX-1e-9));
    const maxX = nX*pasoX;
    const valMin = minimo, valMax = maximo;
    const dy = Math.max(0.000001,valMax-valMin);
    const x = t=>pad.left+Number(t)/maxX*pw;
    const y = v=>pad.top+ph-(Number(v)-valMin)/dy*ph;
    const puntos = [];
    ctx.lineWidth = 1;
    ctx.strokeStyle = "#36516b";
    ctx.fillStyle = "#c5d4e2";
    ctx.font = "12px system-ui, sans-serif";
    ctx.textAlign = "right";
    const nY = Math.round(dy/pasoY);
    const decY = unidad==="%"?0:Math.max(2,batDecimalesEje(pasoY));
    for (let i=0;i<=nY;i++) {
        const v=valMin+pasoY*i, yp=y(v);
        ctx.beginPath();ctx.moveTo(pad.left,yp);ctx.lineTo(w-pad.right,yp);ctx.stroke();
        ctx.fillText(batFormatoNumero(v,decY),pad.left-8,yp+4);
    }
    ctx.textAlign = "center";
    const decX = batDecimalesEje(pasoX);
    for (let i=0;i<=nX;i++) {
        const t=pasoX*i, xp=x(t);
        ctx.beginPath();ctx.moveTo(xp,pad.top);ctx.lineTo(xp,pad.top+ph);ctx.stroke();
        ctx.fillText(batFormatoNumero(t,decX),xp,h-pad.bottom+19);
    }
    ctx.strokeStyle="#8296aa";
    ctx.beginPath();ctx.moveTo(pad.left,pad.top);ctx.lineTo(pad.left,pad.top+ph);ctx.lineTo(w-pad.right,pad.top+ph);ctx.stroke();
    ctx.font="13px system-ui, sans-serif";
    ctx.fillText("Tiempo de uso (h)",pad.left+pw/2,h-7);
    ctx.save();ctx.translate(14,pad.top+ph/2);ctx.rotate(-Math.PI/2);
    ctx.fillText(unidad==="%"?"Carga de batería (%)":"Tensión de batería (V)",0,0);ctx.restore();
    ctx.strokeStyle = color; ctx.lineWidth = 2.4;
    ctx.lineJoin = "round";
    let lineaAbierta=false;
    for (const m of filas) {
        const v=m[campo];
        if (!valido(v)) {
            if (lineaAbierta) {ctx.stroke();lineaAbierta=false;}
            continue;
        }
        const px=x(m.horas_uso), py=y(v);
        puntos.push({x:px,y:py,horas:Number(m.horas_uso),valor:Number(v)});
        if (!lineaAbierta) {ctx.beginPath();ctx.moveTo(px,py);lineaAbierta=true;}
        else ctx.lineTo(px,py);
    }
    if (lineaAbierta) ctx.stroke();
    ctx.fillStyle=color;
    for (const p of puntos) {
        ctx.beginPath();ctx.arc(p.x,p.y,3,0,Math.PI*2);ctx.fill();
    }
    if (!puntos.length) {
        ctx.fillStyle="#c5d4e2";
        ctx.fillText("Sin mediciones válidas",pad.left+pw/2,pad.top+ph/2);
    }
    let seleccionado=-1, fijado=false;
    function ocultar() { tooltip.hidden=true; seleccionado=-1; fijado=false; }
    function mostrar(indice) {
        const p=puntos[indice];
        if (!p) { ocultar(); return; }
        seleccionado=indice;
        const valor=document.createElement("strong");
        valor.textContent=batFormatoNumero(p.valor,unidad==="%"?0:3)+" "+unidad;
        const tiempo=document.createElement("div");
        tiempo.textContent="Tiempo: "+batFormatoNumero(p.horas,3)+" h";
        tooltip.replaceChildren(valor,tiempo);
        tooltip.hidden=false;
        const tw=tooltip.offsetWidth, th=tooltip.offsetHeight;
        tooltip.style.left=Math.max(0,Math.min(w-tw,p.x-tw/2))+"px";
        tooltip.style.top=Math.max(0,Math.min(h-th,p.y-th-12<0?p.y+12:p.y-th-12))+"px";
    }
    function cercano(e) {
        const r=canvas.getBoundingClientRect();
        const px=(e.clientX-r.left)*w/r.width, py=(e.clientY-r.top)*h/r.height;
        let mejor=-1, distancia=e.pointerType==="touch"?25:16;
        puntos.forEach((p,i)=>{const d=Math.hypot(p.x-px,p.y-py);if(d<=distancia){distancia=d;mejor=i;}});
        return mejor;
    }
    canvas.onpointermove=e=>{if(!fijado && e.pointerType!=="touch") mostrar(cercano(e));};
    canvas.onpointerleave=()=>{if(!fijado) ocultar();};
    canvas.onpointerup=e=>{const i=cercano(e);if(i<0 || (fijado && seleccionado===i)) ocultar();else{fijado=true;mostrar(i);}};
    canvas.onpointercancel=()=>{if(!fijado) ocultar();};
    canvas.onblur=()=>ocultar();
    canvas.onkeydown=e=>{
        if(e.key==="Escape") {ocultar();return;}
        if(!puntos.length || !["ArrowLeft","ArrowRight","Home","End"].includes(e.key)) return;
        e.preventDefault();fijado=true;
        const i=e.key==="Home"?0:e.key==="End"?puntos.length-1:seleccionado<0?0:Math.max(0,Math.min(puntos.length-1,seleccionado+(e.key==="ArrowRight"?1:-1)));
        mostrar(i);
    };
}
function batDibujarGraficos() {
    const vs = batMuestrasActuales.map(m=>m.voltaje_v).filter(v=>v!==null&&v!==undefined&&Number.isFinite(Number(v))).map(Number);
    let vMin=3, vMax=4.3;
    if(vs.length) {
        vMin=vs.reduce((a,b)=>Math.min(a,b),Infinity)-0.04;
        vMax=vs.reduce((a,b)=>Math.max(a,b),-Infinity)+0.04;
        if(vMax-vMin<0.2) {const centro=(vMax+vMin)/2;vMin=centro-0.1;vMax=centro+0.1;}
    }
    const paso=batPasoEje(vMax-vMin,5);
    vMin=Math.floor(vMin/paso+1e-9)*paso;
    vMax=Math.ceil(vMax/paso-1e-9)*paso;
    batDibujarLinea("batGraficoVoltaje","voltaje_v",vMin,vMax,paso,"V","#6bc0ed");
    batDibujarLinea("batGraficoPorcentaje","bateria_pct",0,100,25,"%","#34c88a");
}
window.addEventListener("resize", () => { if (batEnsayoActual) batDibujarGraficos(); });
cargarEnsayosBateria();
// La seccion se actualiza mientras Administracion permanece abierta.
setInterval(() => { if (document.visibilityState === "visible") cargarEnsayosBateria(); }, 60000);

function mostrarMensaje(texto, error=false) {
    const elemento = document.getElementById(
        "mensaje"
    );
    elemento.textContent = texto;
    elemento.style.color = error
        ? "#ff9999"
        : "#69bdf2";
}
async function enviarComando(tipo, valor) {
    let descripcion = "";
    if (tipo === "cambiar_modo") {
        descripcion = "Cambiar al modo " + valor;
    }
    if (tipo === "nueva_prueba") {
        descripcion = valor
            ? "Iniciar una nueva prueba en modo " + valor
            : "Iniciar una nueva prueba";
    }
    if (tipo === "cancelar") {
        descripcion = "CANCELAR todo y borrar los datos LOCALES de las dos placas (Supabase se conserva)";
    }
    if (tipo === "detener") {
        descripcion = "Detener el collar al finalizar la transmisión del bloque actual";
    }
    if (!confirm("¿Confirmar: " + descripcion + "?")) {
        return;
    }
    mostrarMensaje("Guardando orden...");
    try {
        const respuesta = await fetch(
            "/admin/api/comandos",
            {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRF-Token": csrfToken
                },
                body: JSON.stringify({
                    tipo: tipo,
                    valor: valor
                })
            }
        );
        const datos = await respuesta.json();
        if (!respuesta.ok) {
            throw new Error(
                datos.error || "Error"
            );
        }
        mostrarMensaje(
            "Orden registrada: #" + datos.comando.id
        );
        await actualizarComandos();
    } catch (error) {
        mostrarMensaje(
            error.message,
            true
        );
    }
}
function fechaOrdenArgentina(valor) {
    const fecha = new Date(valor);
    if (Number.isNaN(fecha.getTime())) return "-";
    return new Intl.DateTimeFormat("es-AR", {
        timeZone: "America/Argentina/Buenos_Aires",
        day: "2-digit",
        month: "2-digit",
        year: "numeric",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
        hourCycle: "h23"
    }).format(fecha);
}
async function actualizarComandos() {
    try {
        const respuesta = await fetch(
            "/admin/api/comandos",
            {
                cache: "no-store"
            }
        );
        if (!respuesta.ok) {
            throw new Error(
                "Error consultando órdenes"
            );
        }
        const datos = await respuesta.json();
        const tabla = document.getElementById(
            "tablaComandos"
        );
        tabla.innerHTML = "";
        (datos.comandos || []).forEach(c => {
            const tr = document.createElement("tr");
            const valores = [
                c.id,
                c.tipo,
                c.valor ?? "-",
                c.estado,
                c.fecha_creacion
                    ? fechaOrdenArgentina(c.fecha_creacion)
                    : "-"
            ];
            valores.forEach(valor => {
                const td = document.createElement("td");
                td.textContent = String(valor);
                tr.appendChild(td);
            });
            const tdAcciones = document.createElement("td");
            if (c.estado === "confirmado") {
                const boton = document.createElement("button");
                boton.className = "peligro";
                boton.textContent = "Eliminar";
                boton.onclick = () => eliminarComando(c.id);
                tdAcciones.appendChild(boton);
            } else {
                tdAcciones.textContent = "—";
            }
            tr.appendChild(tdAcciones);
            tabla.appendChild(tr);
        });
    } catch (error) {
        mostrarMensaje(error.message, true);
    }
}
async function eliminarComando(id) {
    if (!confirm("¿Eliminar definitivamente la orden #" + id + "?")) return;
    try {
        const respuesta = await fetch("/admin/api/comandos/" + encodeURIComponent(id), {
            method: "DELETE", headers: {"X-CSRF-Token": csrfToken}
        });
        const datos = await respuesta.json();
        if (!respuesta.ok) throw new Error(datos.error || "Error al eliminar orden");
        mostrarMensaje("Orden #" + id + " eliminada.");
        await actualizarComandos();
    } catch (error) { mostrarMensaje(error.message, true); }
}
async function limpiarHistorialComandos() {
    if (!confirm("¿Borrar TODAS las órdenes confirmadas? Las pendientes y enviadas se conservarán. Esta acción no se puede deshacer.")) return;
    try {
        const respuesta = await fetch("/admin/api/comandos/historial", {
            method: "DELETE", headers: {"X-CSRF-Token": csrfToken}
        });
        const datos = await respuesta.json();
        if (!respuesta.ok) throw new Error(datos.error || "Error al limpiar historial");
        mostrarMensaje("Historial limpiado. Órdenes eliminadas: " + datos.eliminadas);
        await actualizarComandos();
    } catch (error) { mostrarMensaje(error.message, true); }
}
function cambioPeriodoAdmin() {
    const periodo = document.getElementById(
        "periodoAdmin"
    ).value;
    const selector = document.getElementById(
        "fechaAdmin"
    );
    selector.style.display = (
        periodo === "historico"
    )
        ? "inline-block"
        : "none";
    if (
        periodo !== "historico"
        || selector.value
    ) {
        cargarPruebasAdmin();
    }
}
function cerrarPanelBorrado() {
    document.getElementById("panelBorradoPruebas").style.display = "none";
}
function abrirPanelBorrado(hora) {
    const panel = document.getElementById("panelBorradoPruebas");
    const titulo = document.getElementById("tituloPanelBorrado");
    const botones = document.getElementById("botonesBorradoPruebas");
    titulo.textContent = "Borrar datos: " + hora.fecha_local;
    botones.replaceChildren();
    const ids = [...new Set(hora.pruebas_ids || [])]
        .map(id => String(id))
        .filter(id => /^[1-9][0-9]*$/.test(id));
    const antiguas = Number(hora.ventanas_sin_prueba || 0);
    if (ids.length || antiguas > 0) {
        const botonHora = document.createElement("button");
        botonHora.className = "peligro";
        botonHora.textContent = "Eliminar hora completa";
        botonHora.onclick = () => eliminarHoraCompleta(hora, ids, antiguas, botonHora);
        botones.appendChild(botonHora);
    }
    if (antiguas > 0) {
        const aviso = document.createElement("p");
        aviso.textContent = antiguas + " ventanas antiguas sin ID de prueba. Se pueden borrar sin eliminar las pruebas completas.";
        botones.appendChild(aviso);
        const boton = document.createElement("button");
        boton.className = "peligro";
        boton.textContent = "Eliminar ventanas antiguas (" + antiguas + ")";
        boton.onclick = () => eliminarVentanasAntiguas(hora, antiguas);
        botones.appendChild(boton);
    } else if (ids.length === 0) {
        const aviso = document.createElement("p");
        aviso.textContent = "No hay datos que se puedan eliminar.";
        botones.appendChild(aviso);
    }
    ids.forEach(id => {
        const boton = document.createElement("button");
        boton.className = "peligro";
        boton.textContent = "Eliminar prueba #" + id;
        boton.onclick = () => eliminarPrueba(id);
        botones.appendChild(boton);
    });
    panel.style.display = "block";
    panel.scrollIntoView({behavior: "smooth"});
}
async function eliminarHoraCompleta(hora, ids, antiguas, boton) {
    const cantidad = Number(hora.cantidad || 0);
    if (!confirm("¿Eliminar DEFINITIVAMENTE todos los datos de " + hora.fecha_local + "?\\n" +
        ids.length + " pruebas completas y " + antiguas + " ventanas antiguas sin ID. Total: " + cantidad + " ventanas.\\n" +
        "Se eliminarán las pruebas iniciadas en esa hora con todas sus ventanas y GPS, aunque terminen en la hora siguiente. Esta acción no se puede deshacer.")) return;
    boton.disabled = true;
    try {
        const respuesta = await fetch("/admin/api/hora/" + encodeURIComponent(hora.id), {
            method: "DELETE",
            headers: {"X-CSRF-Token": csrfToken, "Content-Type": "application/json"},
            body: JSON.stringify({pruebas_ids: ids, ventanas_sin_prueba: antiguas, cantidad: cantidad})
        });
        const datos = await respuesta.json();
        if (!respuesta.ok) throw new Error(datos.error || "No se pudo eliminar la hora");
        cerrarDetalle();
        cerrarPanelBorrado();
        mostrarMensaje("Hora eliminada: " + datos.pruebas_eliminadas + " pruebas, " + datos.ventanas_eliminadas + " ventanas y " + datos.posiciones_gps_eliminadas + " posiciones GPS.");
        await cargarPruebasAdmin();
        cargarTimelineAdmin();
    } catch (error) {
        cerrarPanelBorrado();
        mostrarMensaje(error.message, true);
        alert(error.message);
        await cargarPruebasAdmin();
        cargarTimelineAdmin();
    } finally {
        boton.disabled = false;
    }
}
async function eliminarVentanasAntiguas(hora, cantidad) {
    if (!confirm("¿Eliminar DEFINITIVAMENTE las " + cantidad + " ventanas antiguas sin ID de prueba de " + hora.fecha_local + "? Las pruebas con ID y las demás horas se conservarán.")) return;
    try {
        const respuesta = await fetch("/admin/api/hora/" + encodeURIComponent(hora.id) + "/ventanas-antiguas", {
            method: "DELETE",
            headers: {"X-CSRF-Token": csrfToken, "Content-Type": "application/json"},
            body: JSON.stringify({cantidad: cantidad})
        });
        const datos = await respuesta.json();
        if (!respuesta.ok) throw new Error(datos.error || "No se pudo eliminar");
        cerrarDetalle();
        cerrarPanelBorrado();
        mostrarMensaje("Ventanas antiguas eliminadas de Supabase: " + datos.ventanas_eliminadas);
        await cargarPruebasAdmin();
        cargarTimelineAdmin();
    } catch (error) {
        mostrarMensaje(error.message, true);
        alert("No se pudo eliminar: " + error.message);
    }
}
async function eliminarPrueba(id) {
    if (!confirm("¿Eliminar DEFINITIVAMENTE la prueba #" + id + " y todos sus datos GPS/IMU de Supabase?")) return;
    try {
        const respuesta = await fetch("/admin/api/prueba/" + encodeURIComponent(id), {
            method: "DELETE",
            headers: {"X-CSRF-Token": csrfToken}
        });
        const datos = await respuesta.json();
        if (!respuesta.ok) throw new Error(datos.error || "No se pudo eliminar");
        cerrarDetalle();
        cerrarPanelBorrado();
        mostrarMensaje("Prueba #" + id + " eliminada de Supabase");
        await cargarPruebasAdmin();
        cargarTimelineAdmin();
    } catch (error) {
        mostrarMensaje(error.message, true);
        alert("No se pudo eliminar: " + error.message);
    }
}
let revisionCargaPruebasAdmin = 0;
async function cargarPruebasAdmin(esCargaInicial = false) {
    cerrarDetalle();
    const revision = ++revisionCargaPruebasAdmin;
    const periodo = document.getElementById(
        "periodoAdmin"
    ).value;
    const fecha = document.getElementById(
        "fechaAdmin"
    ).value;
    const estado = document.getElementById(
        "estadoPruebas"
    );
    if (
        periodo === "historico"
        && !fecha
    ) {
        estado.textContent = (
            "Seleccioná una fecha."
        );
        return;
    }
    estado.textContent = (
        "Consultando pruebas..."
    );
    let url = (
        "/api/pruebas?periodo="
        + encodeURIComponent(periodo)
    );
    if (periodo === "historico") {
        url += (
            "&fecha="
            + encodeURIComponent(fecha)
        );
    }
    try {
        const respuesta = await fetch(
            url,
            {
                cache: "no-store"
            }
        );
        let datos = await respuesta.json();
        if (revision !== revisionCargaPruebasAdmin) return;
        if (!respuesta.ok) {
            throw new Error(
                datos.error || "Error"
            );
        }

        // Solo en la primera carga: sin pruebas en las últimas 24 horas,
        // mostrar todas las pruebas del último DÍA con registros (Argentina).
        // Los cambios manuales de período nunca activan esta búsqueda.
        if (esCargaInicial && periodo === "24h" &&
            (!Array.isArray(datos.pruebas) || !datos.pruebas.length)) {
            try {
                const respuestaUltima = await fetch(
                    "/api/pruebas?periodo=ultima", {cache: "no-store"}
                );
                if (revision !== revisionCargaPruebasAdmin) return;
                if (respuestaUltima.ok) {
                    const ultima = await respuestaUltima.json();
                    if (revision !== revisionCargaPruebasAdmin) return;
                    const primeraHora = Array.isArray(ultima.pruebas)
                        ? ultima.pruebas[0] : null;
                    // "fecha" es ISO local generado por agrupar_horas().
                    const dia = primeraHora && typeof primeraHora.fecha === "string"
                        ? primeraHora.fecha.slice(0, 10) : "";
                    if (/^[0-9]{4}-[0-9]{2}-[0-9]{2}$/.test(dia)) {
                        const selector = document.getElementById("periodoAdmin");
                        const fechaHistorica = document.getElementById("fechaAdmin");
                        selector.value = "historico";
                        fechaHistorica.value = dia;
                        fechaHistorica.style.display = "inline-block";
                        datos = ultima;
                    }
                }
            } catch (errorUltima) {
                console.warn("No se pudo cargar el último día en Administración:", errorUltima);
            }
        }

        const tabla = document.getElementById(
            "tablaPruebas"
        );
        tabla.innerHTML = "";
        (datos.pruebas || []).forEach(prueba => {
            const tr = document.createElement("tr");
            [
                prueba.fecha_local,
                prueba.cantidad_pruebas,
                prueba.cantidad,
                prueba.comportamiento
            ].forEach(valor => {
                const td = document.createElement("td");
                td.textContent = String(valor);
                tr.appendChild(td);
            });
            const acciones = document.createElement(
                "td"
            );
            const contenedor = document.createElement(
                "div"
            );
            contenedor.className = "acciones";
            const boton = document.createElement(
                "button"
            );
            boton.textContent = "Ver detalle";
            boton.dataset.detalleHora = String(prueba.id);
            boton.setAttribute("aria-controls", "detalle");
            boton.setAttribute("aria-expanded", String(horaDetalleAbierta === String(prueba.id)));
            boton.onclick = () => verPrueba(prueba.id);
            contenedor.appendChild(boton);
            const botonBorrar = document.createElement("button");
            botonBorrar.className = "peligro";
            botonBorrar.textContent = "Borrar datos";
            botonBorrar.onclick = () => abrirPanelBorrado(prueba);
            contenedor.appendChild(botonBorrar);
            const enlace = document.createElement(
                "a"
            );
            enlace.href = (
                "/api/hora/"
                + encodeURIComponent(prueba.id)
                + "/csv"
            );
            enlace.textContent = "Descargar CSV";
            contenedor.appendChild(enlace);
            acciones.appendChild(contenedor);
            tr.appendChild(acciones);
            tabla.appendChild(tr);
        });
        estado.textContent = (
            datos.total_horas
            + " horas · "
            + datos.total_pruebas_individuales
            + " pruebas · "
            + datos.total_ventanas
            + " ventanas"
        );
    } catch (error) {
        estado.textContent = (
            "Error: " + error.message
        );
    }
}
let horaDetalleAbierta = null;
let revisionDetalle = 0;
function actualizarBotonesDetalle() {
    document.querySelectorAll('[data-detalle-hora]').forEach(boton => {
        boton.setAttribute('aria-expanded', String(boton.dataset.detalleHora === horaDetalleAbierta));
    });
}
function cerrarDetalle() {
    ++revisionDetalle;
    horaDetalleAbierta = null;
    document.getElementById("detalle").style.display = "none";
    actualizarBotonesDetalle();
}
async function verPrueba(identificador) {
    identificador = String(identificador);
    if (horaDetalleAbierta === identificador) {
        cerrarDetalle();
        return;
    }
    cerrarDetalle();
    horaDetalleAbierta = identificador;
    actualizarBotonesDetalle();
    const revision = ++revisionDetalle;
    try {
        const respuesta = await fetch(
            "/admin/api/hora/"
            + encodeURIComponent(identificador),
            {
                cache: "no-store"
            }
        );
        const datos = await respuesta.json();
        if (revision !== revisionDetalle) return;
        if (!respuesta.ok) {
            throw new Error(
                datos.error || "Error"
            );
        }
        const detalle = document.getElementById(
            "detalle"
        );
        detalle.style.display = "block";
        document.getElementById(
            "tituloDetalle"
        ).textContent = (
            "Detalle de hora: "
            + (datos.hora || identificador)
        );
        const degradadas = Object.entries(datos.modos_pruebas || {})
            .filter(([, meta]) => meta.degradada_por_memoria === true)
            .map(([id]) => "#" + id);
        const avisoDegradacion = document.getElementById("avisoDegradacionMemoria");
        avisoDegradacion.hidden = degradadas.length === 0;
        avisoDegradacion.textContent = degradadas.length
            ? "Investigador → Usuario (memoria): " + degradadas.join(", ")
            : "";
        const botonesPruebas = document.getElementById("accionesDetallePruebas");
        botonesPruebas.innerHTML = "";
        (datos.pruebas_ids || []).forEach(id => {
            if (!/^[0-9]+$/.test(String(id))) return;
            const boton = document.createElement("button");
            boton.className = "peligro";
            boton.textContent = "Eliminar prueba #" + id;
            boton.onclick = () => eliminarPrueba(id);
            botonesPruebas.appendChild(boton);
        });
        const columnas = [
            "Prueba ID",
            "Ventana",
            "Hora (Argentina)",
            "Comportamiento",
            "Latitud",
            "Longitud",
            "HDOP",
            ...datos.caracteristicas
        ];
        const cabecera = document.getElementById(
            "cabeceraDetalle"
        );
        const cuerpo = document.getElementById(
            "cuerpoDetalle"
        );
        cabecera.innerHTML = "";
        cuerpo.innerHTML = "";
        const trCabecera = document.createElement(
            "tr"
        );
        columnas.forEach(columna => {
            const th = document.createElement(
                "th"
            );
            th.textContent = columna;
            trCabecera.appendChild(th);
        });
        cabecera.appendChild(trCabecera);
        datos.ventanas.forEach(ventana => {
            const tr = document.createElement("tr");
            const valores = [
                ventana.prueba_id ?? "--",
                ventana.tipo === "gps" ? "GPS" : ventana.numero_ventana,
                ventana.fecha_hora || "--",
                ventana.clase_nombre,
                ventana.latitud ?? "--",
                ventana.longitud ?? "--",
                ventana.hdop ?? "--",
                ...ventana.caracteristicas
            ];
            valores.forEach(valor => {
                const td = document.createElement(
                    "td"
                );
                td.textContent = (
                    valor ?? "--"
                );
                tr.appendChild(td);
            });
            cuerpo.appendChild(tr);
        });
        // Ajustar la barra de arriba al ancho real de todas las columnas.
        // Se ejecuta después de insertar el contenido en la tabla.
        actualizarBarraSuperiorDetalle();
        detalle.scrollIntoView({
            behavior: "smooth"
        });
    } catch (error) {
        if (revision !== revisionDetalle) return;
        cerrarDetalle();
        alert(
            "Error: " + error.message
        );
    }
}
// Ambas barras permiten desplazarse horizontalmente por las columnas.
function actualizarBarraSuperiorDetalle() {
    const superior = document.getElementById("barraSuperiorDetalle");
    const contenido = document.getElementById("anchoBarraSuperiorDetalle");
    const inferior = document.getElementById("tablaDetalleInferior");
    const tabla = inferior.querySelector("table");
    if (!tabla) return;
    contenido.style.width = tabla.scrollWidth + "px";
    superior.scrollLeft = inferior.scrollLeft;
}
const barraSuperiorDetalle = document.getElementById("barraSuperiorDetalle");
const tablaDetalleInferior = document.getElementById("tablaDetalleInferior");
barraSuperiorDetalle.addEventListener("scroll", () => {
    tablaDetalleInferior.scrollLeft = barraSuperiorDetalle.scrollLeft;
});
tablaDetalleInferior.addEventListener("scroll", () => {
    barraSuperiorDetalle.scrollLeft = tablaDetalleInferior.scrollLeft;
});
window.addEventListener("resize", actualizarBarraSuperiorDetalle);
function fechaLocalHoy() {
    const ahora = new Date();
    const anio = ahora.getFullYear();
    const mes = String(
        ahora.getMonth() + 1
    ).padStart(2, "0");
    const dia = String(
        ahora.getDate()
    ).padStart(2, "0");
    return anio + "-" + mes + "-" + dia;
}
const nombres = [
    "Quieto",
    "Alimentándose",
    "Caminando",
    "Movimiento rápido",
    "No identificado",
    "Condición confusa"
];
const colores = [
    "#3b82f6", // Quieto: azul
    "#22a06b", // Alimentándose: verde
    "#facc15", // Caminando: amarillo
    "#fb923c", // Movimiento rápido: naranja
    "#a78bfa", // No identificado: violeta
    "#f472b6"  // Condición confusa: rosa
];
const MS_VENTANA_TIMELINE = 3000;
const PASO_HORA_TIMELINE = 15 * 60000;
const ZONA_TIMELINE = 'America/Argentina/Buenos_Aires';
let registros = [];
let revisionTimelineAdmin = 0;
function relojTimeline(ms) {
    return new Date(ms).toLocaleTimeString('es-AR', {
        timeZone: ZONA_TIMELINE,
        hour: '2-digit', minute: '2-digit', hour12: false
    });
}
const COLOR_SIN_DATOS_TIMELINE = '#858585';
function intervalosIMUPorHoraTimeline() {
    const intervalos = [];
    for (const r of registros) {
        if (r.field1 == null || !r.fecha_adquisicion) continue;
        const clase = Number(r.field1);
        const inicio = Date.parse(r.fecha_adquisicion);
        if (!Number.isInteger(clase) || clase < 0 || clase >= nombres.length ||
            !Number.isFinite(inicio) || inicio < Date.UTC(2020, 0, 1)) continue;
        intervalos.push({inicio, fin: inicio + MS_VENTANA_TIMELINE, clase});
    }
    // Evitar contabilizar dos veces un mismo tiempo si existen filas solapadas.
    intervalos.sort((a, b) => a.inicio - b.inicio);
    const unicos = [];
    let ultimoFin = -Infinity;
    for (const tramo of intervalos) {
        const inicio = Math.max(tramo.inicio, ultimoFin);
        if (inicio >= tramo.fin) continue;
        unicos.push({inicio, fin: tramo.fin, clase: tramo.clase});
        ultimoFin = tramo.fin;
    }
    return unicos;
}
function agruparConSinDatosTimeline(intervalos, inicio, fin, pasoMs, ancla = Math.floor(inicio / pasoMs) * pasoMs) {
    if (!Number.isFinite(inicio) || !Number.isFinite(fin) || fin <= inicio || pasoMs <= 0) return [];
    const grupos = [];
    // Los intervalos IMU llegan ordenados y sin solapamientos.
    let indice = 0;
    for (let t = ancla; t < fin; t += pasoMs) {
        const desde = Math.max(inicio, t);
        const hasta = Math.min(fin, t + pasoMs);
        const segmentos = [];
        function agregar(a, b, clase) {
            if (b <= a) return;
            const anterior = segmentos[segmentos.length - 1];
            if (anterior && anterior.clase === clase && anterior.fin === a)
                anterior.fin = b;
            else segmentos.push({inicio: a, fin: b, clase});
        }
        while (indice < intervalos.length && intervalos[indice].fin <= desde) indice++;
        let cursor = desde;
        let j = indice;
        while (j < intervalos.length && intervalos[j].inicio < hasta) {
            const tramo = intervalos[j];
            const a = Math.max(cursor, tramo.inicio, desde);
            const b = Math.min(hasta, tramo.fin);
            if (b > a) {
                agregar(cursor, a, nombres.length);
                agregar(a, b, tramo.clase);
                cursor = b;
            }
            if (tramo.fin > hasta) break;
            j++;
        }
        agregar(cursor, hasta, nombres.length);
        indice = j;
        grupos.push([t, segmentos]);
    }
    return grupos;
}
function coberturaTimeline(grupos) {
    let medido = 0, sinDatos = 0;
    for (const [, segmentos] of grupos) {
        for (const tramo of segmentos) {
            const duracion = tramo.fin - tramo.inicio;
            if (tramo.clase === nombres.length) sinDatos += duracion;
            else medido += duracion;
        }
    }
    return {medido, sinDatos, porcentaje: medido + sinDatos > 0
        ? medido / (medido + sinDatos) * 100 : null};
}
function dibujarCoberturaTimeline(contenedor, grupos) {
    const {medido, sinDatos, porcentaje} = coberturaTimeline(grupos);
    const formato = new Intl.NumberFormat('es-AR', {maximumFractionDigits: 1});
    const minutos = ms => (ms > 0 && ms < 3000 ? '<0,1' : formato.format(ms / 60000)) + ' min';
    const resumen = document.createElement('div');
    resumen.className = 'timeline-cobertura';
    for (const [etiqueta, valor] of [
        ['Tiempo monitoreado', minutos(medido)],
        ['Sin datos', minutos(sinDatos)],
        ['Cobertura temporal', porcentaje == null ? '—' : formato.format(porcentaje) + ' %']
    ]) {
        const item = document.createElement('div');
        item.className = 'timeline-cobertura-item';
        const titulo = document.createElement('div');
        titulo.className = 'timeline-cobertura-titulo';
        titulo.textContent = etiqueta;
        const dato = document.createElement('div');
        dato.className = 'timeline-cobertura-valor';
        dato.textContent = valor;
        item.append(titulo, dato);
        resumen.appendChild(item);
    }
    contenedor.appendChild(resumen);
}
function dibujarResumenTimeline(contenedor, grupos, pasoMs) {
    contenedor.replaceChildren();
    if (!grupos.length) {
        const vacio = document.createElement('div');
        vacio.className = 'timeline-vacio';
        vacio.textContent = 'Sin actividades registradas';
        contenedor.appendChild(vacio);
        return;
    }
    dibujarCoberturaTimeline(contenedor, grupos);
    const tooltip = document.createElement('div');
    tooltip.id = 'timelineTooltipHora';
    tooltip.setAttribute('role', 'tooltip');
    tooltip.hidden = true;
    Object.assign(tooltip.style, {
        position: 'fixed', zIndex: '2000', pointerEvents: 'none',
        background: '#101c2c', color: '#eef6ff', border: '1px solid #59738d',
        borderRadius: '7px', padding: '7px 10px', fontSize: '13px',
        whiteSpace: 'nowrap', boxShadow: '0 3px 10px #0005'
    });
    contenedor.appendChild(tooltip);
    function mostrarHora(evento, segmento, tramo, actividad) {
        const rect = segmento.getBoundingClientRect();
        if (rect.width <= 0) return;
        const proporcion = Math.max(0, Math.min(1,
            (evento.clientX - rect.left) / rect.width));
        const instante = Math.min(tramo.fin - 1,
            tramo.inicio + proporcion * (tramo.fin - tramo.inicio));
        tooltip.textContent = relojTimeline(instante) + ' · ' + actividad;
        tooltip.hidden = false;
        const x = Math.max(4, Math.min(window.innerWidth - tooltip.offsetWidth - 4,
            evento.clientX - tooltip.offsetWidth / 2));
        const y = rect.top - tooltip.offsetHeight - 8;
        tooltip.style.left = x + 'px';
        tooltip.style.top = (y >= 4 ? y : rect.bottom + 8) + 'px';
    }
    for (const [instante, segmentos] of grupos) {
        const fila = document.createElement('div');
        fila.className = 'timeline-fila';
        const titulo = document.createElement('div');
        titulo.className = 'timeline-titulo-fila';
        titulo.textContent = relojTimeline(instante) + ' – ' + relojTimeline(instante + pasoMs);
        const barra = document.createElement('div');
        barra.className = 'timeline-barra-resumen';
        barra.setAttribute('role', 'img');
        const descripcion = [];
        for (const tramo of segmentos) {
            const segmento = document.createElement('div');
            segmento.className = 'timeline-segmento-resumen';
            segmento.style.width = ((tramo.fin - tramo.inicio) / pasoMs * 100) + '%';
            segmento.style.flexShrink = '0';
            // No estirar un tramo parcial al ancho de los 15 minutos.
            // El tiempo fuera del filtro o todavia futuro queda transparente.
            if (descripcion.length === 0)
                segmento.style.marginLeft = ((tramo.inicio - instante) / pasoMs * 100) + '%';
            const sinDatos = tramo.clase === nombres.length;
            segmento.style.backgroundColor = sinDatos ? COLOR_SIN_DATOS_TIMELINE : colores[tramo.clase];
            const actividad = sinDatos ? 'Sin datos' : nombres[tramo.clase];
            const etiqueta = actividad + ': ' + relojTimeline(tramo.inicio) + ' – ' + relojTimeline(tramo.fin);
            segmento.setAttribute('aria-label', etiqueta);
            descripcion.push(etiqueta);
            segmento.addEventListener('pointermove', evento => {
                if (evento.pointerType === 'mouse') mostrarHora(evento, segmento, tramo, actividad);
            });
            segmento.addEventListener('pointerleave', evento => {
                if (evento.pointerType === 'mouse') tooltip.hidden = true;
            });
            segmento.addEventListener('click', evento => mostrarHora(evento, segmento, tramo, actividad));
            barra.appendChild(segmento);
        }
        barra.setAttribute('aria-label', titulo.textContent + '. ' + descripcion.join(', '));
        const eje = document.createElement('div');
        eje.className = 'timeline-eje-hora';
        for (let i = 0; i <= 3; i++) {
            const marca = document.createElement('span');
            marca.textContent = relojTimeline(instante + i * pasoMs / 3);
            eje.appendChild(marca);
        }
        fila.append(titulo, barra, eje);
        contenedor.appendChild(fila);
    }
}
// Cerrar la etiqueta al tocar fuera de las barras o al desplazar la pagina.
function ocultarTooltipTimelineHora() {
    const tooltip = document.getElementById('timelineTooltipHora');
    if (tooltip) tooltip.hidden = true;
}
document.addEventListener('pointerdown', evento => {
    if (!evento.target.closest('#timeline .timeline-segmento-resumen')) ocultarTooltipTimelineHora();
});
window.addEventListener('scroll', ocultarTooltipTimelineHora, {passive: true});

function renderizarTimeline() {
    const selector = document.getElementById('horaTimeline');
    const contenedor = document.getElementById('timeline');
    const desde = selector.value === '' ? NaN : Number(selector.value);
    const hasta = Math.min(desde + 3600000, Date.now());
    const grupos = agruparConSinDatosTimeline(intervalosIMUPorHoraTimeline(),
        desde, hasta, PASO_HORA_TIMELINE, desde);
    if (Number.isFinite(desde) && hasta > desde) {
        while (grupos.length < 4)
            grupos.push([desde + grupos.length * PASO_HORA_TIMELINE, []]);
    }
    dibujarResumenTimeline(contenedor, grupos, PASO_HORA_TIMELINE);
    const leyenda = document.getElementById('leyendaTimeline');
    leyenda.replaceChildren();
    for (let i = 0; i <= nombres.length; i++) {
        const sinDatos = i === nombres.length;
        const item = document.createElement('span');
        item.className = 'timeline-leyenda-item';
        const color = document.createElement('span');
        color.className = 'timeline-leyenda-color';
        color.style.backgroundColor = sinDatos ? COLOR_SIN_DATOS_TIMELINE : colores[i];
        const nombre = document.createElement('span');
        nombre.textContent = sinDatos ? 'Sin datos' : nombres[i];
        item.append(color, nombre);
        leyenda.appendChild(item);
    }
}
async function cargarTimelineAdmin(buscarUltima = false) {
    const revision = ++revisionTimelineAdmin;
    const fecha = document.getElementById('fechaTimelineAdmin').value;
    const selector = document.getElementById('horaTimeline');
    const previo = selector.value;
    const mensaje = document.getElementById('mensajeTimelineAdmin');
    registros = [];
    selector.replaceChildren();
    selector.disabled = true;
    document.getElementById('timeline').replaceChildren();
    document.getElementById('leyendaTimeline').replaceChildren();
    mensaje.textContent = '';
    if (!fecha) return;
    try {
        const respuesta = await fetch('/admin/api/actividades?fecha=' + encodeURIComponent(fecha) + (buscarUltima ? '&ultima=1' : ''), {cache:'no-store'});
        const datos = await respuesta.json();
        if (revision !== revisionTimelineAdmin) return;
        if (!respuesta.ok) throw new Error(datos.error || 'Error de consulta');
        registros = datos.feeds || [];
        const fechaEfectiva = datos.fecha || fecha;
        document.getElementById('fechaTimelineAdmin').value = fechaEfectiva;
        const inicio = Date.parse(fechaEfectiva + 'T00:00:00-03:00');
        const fin = Math.min(inicio + 86400000, Date.now());
        const horas = new Set();
        for (const tramo of intervalosIMUPorHoraTimeline()) {
            const a = Math.max(tramo.inicio, inicio);
            const b = Math.min(tramo.fin, fin);
            for (let t = Math.floor(a / 3600000) * 3600000; a < b && t < b; t += 3600000)
                horas.add(t);
        }
        const ordenadas = [...horas].sort((a,b) => b-a);
        for (const t of ordenadas) {
            const opcion = document.createElement('option');
            opcion.value = String(t);
            opcion.textContent = relojTimeline(t) + ' – ' + relojTimeline(t + 3600000);
            selector.appendChild(opcion);
        }
        if (ordenadas.some(t => String(t) === previo)) selector.value = previo;
        selector.disabled = !ordenadas.length;
        renderizarTimeline();
    } catch (error) {
        if (revision !== revisionTimelineAdmin) return;
        mensaje.textContent = error.message;
    }
}
// Build ISO date independently of browser locale conventions.
const partesFechaTimeline = new Intl.DateTimeFormat('en-CA', {timeZone: ZONA_TIMELINE,
    year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(new Date());
const parteFechaTimeline = tipo => partesFechaTimeline.find(p => p.type === tipo).value;
document.getElementById('fechaTimelineAdmin').value = parteFechaTimeline('year')+'-'+parteFechaTimeline('month')+'-'+parteFechaTimeline('day');
document.getElementById('fechaTimelineAdmin').max = document.getElementById('fechaTimelineAdmin').value;
// Ensayos de alcance: sin órdenes START/STOP del funcionamiento normal.
let alcanceRevision=0;
const alcanceFmt=(v,d=1)=>v==null?"—":Number(v).toLocaleString("es-AR",{maximumFractionDigits:d});
async function alcancePeticion(url, options={}) {
    const r=await fetch(url,{cache:"no-store",...options,headers:{"Content-Type":"application/json","X-CSRF-Token":csrfToken,...(options.headers||{})}});
    const d=await r.json();
    if(!r.ok)throw new Error(d.error||"Error de comunicación");
    return d;
}
function alcanceGrafico(id, ensayos, campo, unidad, porcentaje=false) {
    const raiz=document.getElementById(id); raiz.replaceChildren();
    const datos=ensayos.filter(e=>e.distancia_m!=null&&e[campo]!=null).map(e=>({x:Number(e.distancia_m),y:Number(e[campo]),id:e.rafaga,emitidos:e.emitidos,previstos:e.paquetes_previstos,recibidos:e.recibidos})).sort((a,b)=>a.x-b.x);
    if(!datos.length){raiz.textContent="Sin mediciones";return;}
    const ns="http://www.w3.org/2000/svg", svg=document.createElementNS(ns,"svg");
    svg.setAttribute("viewBox","0 0 410 250");svg.setAttribute("width","100%");svg.setAttribute("role","img");svg.setAttribute("aria-label",unidad+" frente a distancia");
    const add=(tag,attrs,txt)=>{const n=document.createElementNS(ns,tag);Object.entries(attrs).forEach(([k,v])=>n.setAttribute(k,String(v)));if(txt!=null)n.textContent=txt;svg.appendChild(n);return n;};
    const l=65,r=395,t=15,b=205;
    const xmax=Math.max(1,...datos.map(p=>p.x))*1.05;
    let ymin=porcentaje?0:Math.floor(Math.min(...datos.map(p=>p.y))/5)*5-5;
    let ymax=porcentaje?100:Math.ceil(Math.max(...datos.map(p=>p.y))/5)*5+5;
    const X=x=>l+x/xmax*(r-l),Y=y=>b-(y-ymin)/(ymax-ymin)*(b-t);
    for(let i=0;i<=4;i++){
        const y=ymin+(ymax-ymin)*i/4,x=xmax*i/4;
        add("line",{x1:l,x2:r,y1:Y(y),y2:Y(y),stroke:"currentColor",opacity:.15});
        add("text",{x:l-7,y:Y(y)+4,"text-anchor":"end",fill:"currentColor","font-size":11},alcanceFmt(y));
        add("text",{x:X(x),y:b+17,"text-anchor":"middle",fill:"currentColor","font-size":11},alcanceFmt(x,0));
    }
    add("path",{d:`M${l} ${t}V${b}H${r}`,stroke:"currentColor",fill:"none",opacity:.6});
    add("text",{x:(l+r)/2,y:243,"text-anchor":"middle",fill:"currentColor","font-size":12},"Distancia (m)");
    add("text",{transform:"translate(15 110) rotate(-90)","text-anchor":"middle",fill:"currentColor","font-size":12},unidad);
    if(datos.length>1)add("polyline",{points:datos.map(p=>`${X(p.x)},${Y(p.y)}`).join(" "),fill:"none",stroke:"#3b82f6","stroke-width":1.5,opacity:.65});
    for(const p of datos){const provisional=porcentaje&&p.emitidos==null;const c=add("circle",{cx:X(p.x),cy:Y(p.y),r:4,fill:provisional?"none":"#3b82f6",stroke:"#3b82f6","stroke-width":1.5,tabindex:0});const tip=document.createElementNS(ns,"title");tip.textContent=`${alcanceFmt(p.x)} m · ${alcanceFmt(p.y,2)} ${unidad}`+(porcentaje?` · ${p.recibidos}/${p.emitidos??p.previstos}`+(provisional?" previstos":" emitidos"):"");c.setAttribute("aria-label",tip.textContent);c.appendChild(tip);}
    raiz.appendChild(svg);
}
let alcanceSeleccion=null;
async function cargarAlcance(){
    const revision=++alcanceRevision, msg=document.getElementById("alcanceMensaje");msg.hidden=true;
    try{
        const d=await alcancePeticion("/admin/api/alcance");if(revision!==alcanceRevision)return;
        if(alcanceSeleccion!==null&&!d.ensayos.some(e=>e.id===alcanceSeleccion))alcanceSeleccion=null;
        const tbody=document.getElementById("alcanceTabla");tbody.replaceChildren();
        for(const e of d.ensayos){
            const tr=document.createElement("tr");
            for(const v of [batFechaArgentina(e.inicio),alcanceFmt(e.distancia_max_m,0)]){const td=document.createElement("td");td.textContent=v;tr.appendChild(td);}
            const td=document.createElement("td"),acciones=document.createElement("div");acciones.className="acciones";td.appendChild(acciones);
            const boton=(texto,fn)=>{const b=document.createElement("button");b.type="button";b.textContent=texto;b.addEventListener("click",fn);acciones.appendChild(b);};
            boton(alcanceSeleccion===e.id?"Ocultar gráficos":"Ver gráficos",()=>{alcanceSeleccion=alcanceSeleccion===e.id?null:e.id;cargarAlcance();});
            boton("Descargar CSV",()=>{window.location.href=`/admin/api/alcance/${e.id}/csv`;});
            boton("Eliminar",async()=>{if(!confirm("¿Eliminar el ensayo y sus mediciones?"))return;try{await alcancePeticion(`/admin/api/alcance/${e.id}`,{method:"DELETE"});if(alcanceSeleccion===e.id)alcanceSeleccion=null;await cargarAlcance();}catch(error){msg.textContent=error.message;msg.hidden=false;}});
            tr.appendChild(td);tbody.appendChild(tr);
        }
        const graficos=document.getElementById("alcanceGraficos");
        graficos.hidden=alcanceSeleccion===null;graficos.style.display=graficos.hidden?"none":"";
        if(alcanceSeleccion!==null){
            const det=await alcancePeticion(`/admin/api/alcance/${alcanceSeleccion}`);if(revision!==alcanceRevision)return;
            alcanceGrafico("alcanceRSSI",det.puntos,"rssi_medio","RSSI (dBm)");
            alcanceGrafico("alcanceRecepcion",det.puntos,"recepcion_pct","Recepción (%)",true);
        }
    }catch(e){if(revision===alcanceRevision){msg.textContent=e.message;msg.hidden=false;}}
}
document.getElementById("alcanceArchivo").addEventListener("change",async ev=>{
    const f=ev.target.files[0];if(!f)return;const msg=document.getElementById("alcanceMensaje"),form=new FormData();form.append("archivo",f);
    try{const r=await fetch("/admin/api/alcance/importar",{method:"POST",headers:{"X-CSRF-Token":csrfToken},body:form});const d=await r.json();if(!r.ok)throw new Error(d.error||"Error de importación");await cargarAlcance();}
    catch(e){msg.textContent=e.message;msg.hidden=false;}finally{ev.target.value="";}
});
cargarAlcance();
setInterval(()=>{if(document.visibilityState==="visible")cargarAlcance();},60000);

cargarTimelineAdmin(true);
document.getElementById(
    "fechaAdmin"
).value = fechaLocalHoy();
cargarPruebasAdmin(true);
setInterval(
    actualizarComandos,
    30000
);
</script>
</body>
</html>
"""



# ============================================================
# ADMINISTRACIÓN - ENSAYOS DE AUTONOMÍA
# Datos de LoRa y compatibilidad de importaciones antiguas.
# ============================================================

CABECERA_CSV_BATERIA = (
    "horas_uso", "fecha_utc", "voltaje_v", "bateria_pct", "usb_conectado"
)
BAT_MAX_CSV_BYTES = 2 * 1024 * 1024
BAT_MAX_MUESTRAS = 20000


def bat_admin_error():
    if not administrador_autenticado():
        return jsonify({"error": "No autorizado"}), 401
    return None


def bat_numero(texto, campo, linea, *, min_val=None, max_val=None, entero=False):
    if texto is None or str(texto).strip() == "":
        return None
    try:
        valor = float(str(texto).strip())
        if not math.isfinite(valor):
            raise ValueError()
        if entero and not valor.is_integer():
            raise ValueError()
        if min_val is not None and valor < min_val:
            raise ValueError()
        if max_val is not None and valor > max_val:
            raise ValueError()
    except (ValueError, OverflowError):
        raise ValueError(f"CSV línea {linea}: {campo} no válido.")
    return int(valor) if entero else valor


def bat_procesar_csv(texto_csv):
    # Acepta tanto el CSV guardado como el texto exportado por BAT_EXPORTAR.
    lineas = texto_csv.replace("\r\n", "\n").replace("\r", "\n").splitlines()
    indice = None
    for i, l in enumerate(lineas):
        if l.strip().lstrip("\ufeff").replace(" ", "") == ",".join(CABECERA_CSV_BATERIA):
            indice = i
            break
    if indice is None:
        raise ValueError("No se encontró la cabecera del CSV de batería de la TTGO.")

    cuerpo = []
    for linea in lineas[indice:]:
        if linea.strip().startswith("=== FIN CSV BATERIA ==="):
            break
        if linea.strip():
            cuerpo.append(linea)
    lector = csv.DictReader(io.StringIO("\n".join(cuerpo)), strict=True)
    if not lector.fieldnames or tuple(s.strip() for s in lector.fieldnames) != CABECERA_CSV_BATERIA:
        raise ValueError("Las columnas del archivo de batería no son válidas.")

    muestras = []
    anterior = -1.0
    for i, fila in enumerate(lector, 2):
        if i > BAT_MAX_MUESTRAS + 1:
            raise ValueError("Demasiadas mediciones en un solo archivo.")
        if None in fila or any(v is None for v in fila.values()):
            raise ValueError(f"CSV línea {i}: cantidad de columnas incorrecta.")
        horas = bat_numero(fila["horas_uso"], "horas_uso", i, min_val=0, max_val=100000)
        if horas is None:
            raise ValueError(f"CSV línea {i}: falta horas_uso.")
        if horas + 1e-8 < anterior:
            raise ValueError(f"CSV línea {i}: las horas de uso deben estar ordenadas.")
        anterior = horas
        voltaje = bat_numero(fila["voltaje_v"], "voltaje_v", i, min_val=2.0, max_val=5.0)
        porcentaje = bat_numero(fila["bateria_pct"], "bateria_pct", i, min_val=0, max_val=100, entero=True)
        usb = bat_numero(fila["usb_conectado"], "usb_conectado", i, min_val=0, max_val=1, entero=True)
        fecha_raw = fila["fecha_utc"].strip()
        fecha = None
        if fecha_raw:
            try:
                d = datetime.fromisoformat(fecha_raw.replace("Z", "+00:00"))
                if d.tzinfo is None or d.utcoffset() != timedelta(0):
                    raise ValueError()
                fecha = d.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
            except ValueError:
                raise ValueError(f"CSV línea {i}: fecha_utc debe estar en UTC.")
        muestras.append({
            "numero_muestra": len(muestras)+1,
            "horas_uso": horas,
            "fecha_utc": fecha,
            "voltaje_v": voltaje,
            "bateria_pct": porcentaje,
            "usb_conectado": None if usb is None else bool(usb),
        })
    if not muestras:
        raise ValueError("El CSV de batería no tiene mediciones.")
    return muestras


def bat_horas_relativas(horas, origen):
    """Tiempo desde la primera muestra conservada, sin alterar la telemetría original."""
    return round(max(0.0, float(horas) - float(origen)), 6)


def bat_fecha_inicio_fin(muestras):
    fechas = [m["fecha_utc"] for m in muestras if m["fecha_utc"]]
    return (fechas[0], fechas[-1]) if fechas else (None, None)


@app.route("/admin/api/bateria/ensayos", methods=["GET"])
def bat_listar_ensayos():
    error = bat_admin_error()
    if error: return error
    try:
        registros = supabase_get("ensayos_bateria", {
            "select": "id,nombre,fecha_importacion,duracion_horas,total_muestras,fecha_inicio_utc,fecha_fin_utc",
            "order": "fecha_importacion.desc,id.desc",
            "limit": 100,
        })
        # duracion_horas en Supabase sigue siendo el máximo acumulado de la TTGO.
        # Restar la primera muestra real de cada ensayo también corrige registros existentes.
        for ensayo in registros:
            primera = supabase_get("muestras_bateria", {
                "select": "horas_uso", "ensayo_id": f"eq.{ensayo['id']}",
                "order": "horas_uso.asc,numero_muestra.asc", "limit": 1,
            })
            ensayo["duracion_horas"] = (
                bat_horas_relativas(ensayo["duracion_horas"] or 0, primera[0]["horas_uso"])
                if primera else 0.0
            )
        return jsonify({"ensayos": registros})
    except (requests.RequestException, RuntimeError):
        app.logger.exception("Error listando ensayos de batería")
        return jsonify({"error": "No se pudieron consultar los ensayos de batería. Comprobá el SQL de Supabase."}), 502


@app.route("/admin/api/bateria/importar", methods=["POST"])
def bat_importar_ensayo():
    error = bat_admin_error()
    if error: return error
    if not csrf_valido():
        return jsonify({"error": "Solicitud no autorizada (CSRF)."}), 403
    archivo = request.files.get("archivo")
    if not archivo or not archivo.filename:
        return jsonify({"error": "Seleccioná un archivo CSV."}), 400
    if not archivo.filename.lower().endswith((".csv", ".txt")):
        return jsonify({"error": "El archivo debe ser CSV o TXT."}), 400
    contenido = archivo.read(BAT_MAX_CSV_BYTES+1)
    if len(contenido) > BAT_MAX_CSV_BYTES:
        return jsonify({"error": "El CSV supera 2 MB."}), 413
    try:
        texto_csv = contenido.decode("utf-8-sig")
        muestras = bat_procesar_csv(texto_csv)
    except UnicodeDecodeError:
        return jsonify({"error": "El CSV debe estar codificado en UTF-8."}), 400
    except (ValueError, csv.Error) as exc:
        return jsonify({"error": str(exc)}), 400

    # Identidad estable para evitar importar dos veces el mismo registro.
    huella = hashlib.sha256(
        ("PIPBAT_CSV1\n" + "\n".join(
            f"{m['horas_uso']:.5f}|{m['fecha_utc'] or ''}|{m['voltaje_v']}|"
            f"{m['bateria_pct']}|{m['usb_conectado']}" for m in muestras
        )).encode("utf-8")
    ).hexdigest()
    nombre = os.path.basename(archivo.filename.replace("\\", "/"))[:100]
    fechas = bat_fecha_inicio_fin(muestras)
    nuevos = []
    try:
        ya_existentes = supabase_get("ensayos_bateria", {
            "select": "id", "datos_hash": f"eq.{huella}", "limit": 1
        })
        if ya_existentes:
            return jsonify({"ensayo_id": ya_existentes[0]["id"], "duplicado": True})
        nuevos = supabase_post("ensayos_bateria", {
            "nombre": nombre,
            "dispositivo": DISPOSITIVO,
            "fecha_inicio_utc": fechas[0],
            "fecha_fin_utc": fechas[1],
            "duracion_horas": muestras[-1]["horas_uso"],
            "total_muestras": len(muestras),
            "datos_hash": huella,
        })
        if not nuevos:
            raise RuntimeError("Supabase no devolvió el ensayo guardado.")
        ensayo_id = nuevos[0]["id"]
        for n in range(0,len(muestras),250):
            bloque = [dict(m,ensayo_id=ensayo_id) for m in muestras[n:n+250]]
            supabase_post("muestras_bateria", bloque)
        return jsonify({"ensayo_id": ensayo_id, "duplicado": False, "total_muestras": len(muestras)}), 201
    except (requests.RequestException, RuntimeError):
        app.logger.exception("Error importando ensayo de batería")
        if nuevos:
            try:
                supabase_delete("ensayos_bateria", {"id": f"eq.{nuevos[0]['id']}"})
            except (requests.RequestException, RuntimeError):
                app.logger.exception("No se pudo revertir la importación incompleta")
        return jsonify({"error": "No se pudo guardar el ensayo. Comprobá la conexión y las tablas de Supabase."}), 502


@app.route("/admin/api/bateria/ensayos/<int:ensayo_id>", methods=["GET", "DELETE"])
def bat_detalle_o_eliminar_ensayo(ensayo_id):
    error = bat_admin_error()
    if error: return error
    if request.method == "DELETE" and not csrf_valido():
        return jsonify({"error": "Solicitud no autorizada (CSRF)."}), 403
    try:
        ensayos = supabase_get("ensayos_bateria", {
            "select":"*", "id":f"eq.{ensayo_id}", "limit":1
        })
        if not ensayos:
            return jsonify({"error":"Ensayo de batería no encontrado."}), 404
        if request.method == "DELETE":
            supabase_delete("ensayos_bateria", {"id":f"eq.{ensayo_id}"})
            return jsonify({"ok":True})
        muestras = []
        inicio = 0
        while True:
            parte = supabase_get("muestras_bateria", {
                "select":"numero_muestra,horas_uso,fecha_utc,voltaje_v,bateria_pct,usb_conectado",
                "ensayo_id":f"eq.{ensayo_id}",
                "order":"horas_uso.asc,numero_muestra.asc", "limit":500, "offset":inicio,
            })
            muestras.extend(parte)
            if len(parte)<500 or len(muestras)>BAT_MAX_MUESTRAS:
                break
            inicio += 500
        ensayo = ensayos[0]
        origen = muestras[0]["horas_uso"] if muestras else 0.0
        ensayo["duracion_horas"] = bat_horas_relativas(ensayo["duracion_horas"] or 0, origen) if muestras else 0.0
        for m in muestras:
            m["horas_uso"] = bat_horas_relativas(m["horas_uso"], origen)
        return jsonify({"ensayo":ensayo, "muestras":muestras})
    except (requests.RequestException, RuntimeError):
        app.logger.exception("Error consultando ensayo de batería")
        return jsonify({"error":"Error consultando el ensayo de batería."}), 502


@app.route("/admin/api/bateria/ensayos/<int:ensayo_id>/csv", methods=["GET"])
def bat_descargar_ensayo(ensayo_id):
    error = bat_admin_error()
    if error: return error
    try:
        ensayos = supabase_get("ensayos_bateria", {"select":"id", "id":f"eq.{ensayo_id}", "limit":1})
        if not ensayos:
            return jsonify({"error":"Ensayo no encontrado."}), 404
        salida = io.StringIO()
        writer = csv.writer(salida)
        writer.writerow(CABECERA_CSV_BATERIA)
        inicio=0
        origen = None
        while True:
            parte = supabase_get("muestras_bateria", {
                "select":"horas_uso,fecha_utc,voltaje_v,bateria_pct,usb_conectado",
                "ensayo_id":f"eq.{ensayo_id}", "order":"horas_uso.asc,numero_muestra.asc", "limit":500, "offset":inicio,
            })
            for m in parte:
                if origen is None:
                    origen = m["horas_uso"]
                writer.writerow([
                    f"{bat_horas_relativas(m['horas_uso'], origen):.5f}", m["fecha_utc"] or "",
                    "" if m["voltaje_v"] is None else f"{float(m['voltaje_v']):.3f}",
                    "" if m["bateria_pct"] is None else m["bateria_pct"],
                    "" if m["usb_conectado"] is None else ("1" if m["usb_conectado"] else "0"),
                ])
            if len(parte)<500: break
            inicio+=500
        return Response(salida.getvalue().encode("utf-8-sig"), mimetype="text/csv",
                        headers={"Content-Disposition":f"attachment; filename=ensayo_bateria_{ensayo_id}.csv"})
    except (requests.RequestException,RuntimeError):
        app.logger.exception("Error descargando ensayo de batería")
        return jsonify({"error":"No se pudo descargar el ensayo."}),502


# ============================================================
# ADMINISTRACIÓN - FIABILIDAD DE INFORMACIÓN LoRa
# ============================================================

@app.route("/admin/api/fiabilidad", methods=["GET"])
def admin_fiabilidad():
    """Mide ventanas válidas persistidas / generadas de pruebas LoRa detectadas.

    Se incluyen las recepciones incompletas detectadas en dragino_pip_paquetes
    aunque todavía no estén en ingestas_lora. Nunca se dan por recibidas
    ventanas sin registros confirmados en Supabase.
    """
    if not administrador_autenticado():
        return jsonify({"error": "No autorizado"}), 401

    try:
        limite = int(request.args.get("limite", "50"))
        if limite not in (20, 50, 100):
            return jsonify({"error": "Cantidad de pruebas inválida"}), 400

        # La tabla creada por este mismo app registra paquetes incluso
        # si la transmisión nunca terminó o falló su persistencia.
        with engine.connect() as con:
            filas_paquetes = con.execute(text("""
                SELECT collar_id, test_id,
                       MAX(CASE WHEN indice = -1 THEN hexdata ELSE NULL END) AS fin_hex,
                       MAX(CASE WHEN indice = 0 THEN tipo ELSE NULL END) AS tipo_cabecera
                FROM dragino_pip_paquetes
                WHERE collar_id = :collar_id
                GROUP BY collar_id, test_id
                ORDER BY test_id DESC
                LIMIT :limite
            """), {"collar_id": DISPOSITIVO, "limite": limite}).mappings().all()

        por_id = {}
        for fila in filas_paquetes:
            test_id = int(fila["test_id"])
            fin = fila["fin_hex"]
            interrumpida = False
            esperadas = 150
            if fin:
                b = bytes.fromhex(fin)
                if len(b) in (14, 15) and b[:2] == b'PC' and b[3] == 6:
                    _, _, _, _, cantidad, _ = struct.unpack_from('<2sBBIHH', b)
                    # END especifica el número real de ventanas generadas.
                    # Si la adquisición se interrumpió, no inventamos ventanas.
                    if 1 <= cantidad <= 150:
                        esperadas = cantidad
                    interrumpida = bool(b[13])
            por_id[test_id] = {
                "test_id": test_id,
                "prueba_id": None,
                "esperadas": esperadas,
                "recibidas": 0,
                "interrumpida": interrumpida,
                "con_fin": bool(fin),
                "persistida": False,
            }

        # Ingestas finalizadas y las que fallaron parcialmente en Supabase.
        ingestas = supabase_get("ingestas_lora", {
            "select": "collar_id,test_id,prueba_id,estado",
            "collar_id": f"eq.{DISPOSITIVO}",
            "order": "test_id.desc",
            "limit": limite
        })
        for ing in ingestas:
            test_id = int(ing["test_id"])
            r = por_id.setdefault(test_id, {
                "test_id": test_id,
                "prueba_id": None,
                "esperadas": 150,
                "recibidas": 0,
                "interrumpida": False,
                "con_fin": False,
                "persistida": False,
            })
            r["prueba_id"] = int(ing["prueba_id"]) if ing.get("prueba_id") is not None else None
            r["persistida"] = (ing.get("estado") == "finalizada")

        # El resultado corresponde a las últimas N pruebas identificables.
        # Evita presentar como tasa histórica el subconjunto paginado.
        ids_ordenados = sorted(por_id, reverse=True)[:limite]
        pruebas = [por_id[x] for x in ids_ordenados]
        ids_supabase = sorted({r["prueba_id"] for r in pruebas if r["prueba_id"] is not None})
        ventanas_por_prueba = {pid: set() for pid in ids_supabase}
        if ids_supabase:
            id_filtro = "in.(" + ",".join(str(i) for i in ids_supabase) + ")"
            desplazamiento = 0
            while True:
                tamano = 1000
                filas = supabase_get("ventanas", {
                    "select": "prueba_id,numero_ventana",
                    "prueba_id": id_filtro,
                    "order": "prueba_id.asc,numero_ventana.asc",
                    "limit": tamano,
                    "offset": desplazamiento
                })
                for v in filas:
                    pid = int(v["prueba_id"])
                    numero = v.get("numero_ventana")
                    if numero is not None and 1 <= int(numero) <= 150:
                        ventanas_por_prueba[pid].add(int(numero))
                if len(filas) < tamano:
                    break
                desplazamiento += tamano

        total_esperadas = 0
        total_recibidas = 0
        completas = 0
        for r in pruebas:
            pid = r["prueba_id"]
            recibidas = len(ventanas_por_prueba.get(pid, set())) if pid is not None else 0
            # No contar datos de otra sesión ni cantidades superiores a END.
            r["recibidas"] = min(recibidas, r["esperadas"])
            r["tasa"] = round(100.0 * r["recibidas"] / r["esperadas"], 1)
            if r["persistida"] and r["recibidas"] == r["esperadas"]:
                if not r["interrumpida"] and r["esperadas"] == 150:
                    completas += 1
                    r["estado"] = "Guardada"
                else:
                    r["estado"] = "Guardada (interrumpida)"
            elif r["persistida"]:
                r["estado"] = "Parcial"
            else:
                r["estado"] = "Sin guardar"
            total_esperadas += r["esperadas"]
            total_recibidas += r["recibidas"]
            # Solo exponer los campos necesarios al navegador.
            for campo in ("prueba_id", "interrumpida", "con_fin", "persistida"):
                del r[campo]

        tasa = round(100.0 * total_recibidas / total_esperadas, 1) if total_esperadas else 0.0
        return jsonify({
            "resumen": {
                "total_pruebas": len(pruebas),
                "esperadas": total_esperadas,
                "recibidas": total_recibidas,
                "completas": completas,
                "tasa": tasa
            },
            "pruebas": pruebas
        })
    except (requests.RequestException, RuntimeError, ValueError, TypeError, OverflowError):
        app.logger.exception("Error calculando fiabilidad de transmisión")
        return jsonify({"error": "No se pudieron consultar las pruebas LoRa."}), 502


# ============================================================
# ADMINISTRACION - LOGIN
# ============================================================

@app.route(
    "/admin/login",
    methods=["GET", "POST"]
)
def admin_login():

    if administrador_autenticado():

        return redirect(
            url_for("admin_panel")
        )

    error = None

    if request.method == "POST":

        usuario = request.form.get(
            "usuario",
            ""
        )

        contrasena = request.form.get(
            "contrasena",
            ""
        )

        usuario_ok = bool(
            ADMIN_USER
            and hmac.compare_digest(
                usuario,
                ADMIN_USER
            )
        )

        contrasena_ok = bool(
            ADMIN_PASSWORD
            and hmac.compare_digest(
                contrasena,
                ADMIN_PASSWORD
            )
        )

        if usuario_ok and contrasena_ok:

            session.clear()

            session.permanent = True

            session["administrador"] = True

            session["csrf_token"] = (
                secrets.token_urlsafe(32)
            )

            return redirect(
                url_for("admin_panel")
            )

        error = (
            "Usuario o contraseña incorrectos"
        )

    return render_template_string(
        HTML_LOGIN,
        css=CSS,
        error=error,
        logo_unco=LOGO_UNCO
    )


# ============================================================
# ADMINISTRACION - PANEL
# ============================================================

@app.route("/admin")
def admin_panel():

    if not administrador_autenticado():

        return redirect(
            url_for("admin_login")
        )

    if not session.get("csrf_token"):

        session["csrf_token"] = (
            secrets.token_urlsafe(32)
        )

    dispositivo = None

    comandos = []

    try:

        dispositivo = consultar_dispositivo()

        if dispositivo:

            comandos = consultar_comandos(
                dispositivo["id"]
            )

    except (
        requests.RequestException,
        RuntimeError
    ):

        app.logger.exception(
            "Error cargando administración"
        )

    return render_template_string(
        HTML_ADMIN,
        css=CSS,
        dispositivo=dispositivo,
        comandos=comandos,
        fecha_local=fecha_local,
        csrf_token=session["csrf_token"],
        logo_unco=LOGO_UNCO,
        logo_boca=LOGO_BOCA
    )


# ============================================================
# ADMINISTRACION - LOGOUT
# ============================================================

@app.route("/admin/logout")
def admin_logout():

    session.clear()

    return redirect(
        url_for("admin_login")
    )


# ============================================================
# ADMINISTRACION - CONSULTAR COMANDOS
# ============================================================

@app.route(
    "/admin/api/comandos",
    methods=["GET"]
)
def admin_consultar_comandos():

    if not administrador_autenticado():

        return jsonify({
            "error": "No autorizado"
        }), 401

    try:

        dispositivo = consultar_dispositivo()

        if not dispositivo:

            return jsonify({
                "error": (
                    "Dispositivo no encontrado"
                )
            }), 404

        comandos = consultar_comandos(
            dispositivo["id"]
        )

        return jsonify({
            "dispositivo": DISPOSITIVO,
            "comandos": comandos
        })

    except (
        requests.RequestException,
        RuntimeError
    ):

        app.logger.exception(
            "Error consultando comandos"
        )

        return jsonify({
            "error": "Error de Supabase"
        }), 502


# ============================================================
# ADMINISTRACION - BORRAR ORDENES CONFIRMADAS
# ============================================================

@app.route("/admin/api/comandos/historial", methods=["DELETE"])
def admin_limpiar_historial_comandos():
    if not administrador_autenticado():
        return jsonify({"error": "No autorizado"}), 401
    if not csrf_valido():
        return jsonify({"error": "Sesión inválida"}), 403
    try:
        dispositivo = consultar_dispositivo()
        if not dispositivo:
            return jsonify({"error": "Dispositivo no encontrado"}), 404
        eliminadas = supabase_delete("comandos", {
            "dispositivo_id": f"eq.{dispositivo['id']}",
            "estado": "eq.confirmado"
        })
        return jsonify({"estado": "OK", "eliminadas": len(eliminadas)})
    except (requests.RequestException, RuntimeError):
        app.logger.exception("Error limpiando historial de órdenes")
        return jsonify({"error": "Error de Supabase"}), 502


@app.route("/admin/api/comandos/<int:comando_id>", methods=["DELETE"])
def admin_eliminar_comando(comando_id):
    if not administrador_autenticado():
        return jsonify({"error": "No autorizado"}), 401
    if not csrf_valido():
        return jsonify({"error": "Sesión inválida"}), 403
    if comando_id < 1:
        return jsonify({"error": "ID inválido"}), 400
    try:
        dispositivo = consultar_dispositivo()
        if not dispositivo:
            return jsonify({"error": "Dispositivo no encontrado"}), 404
        eliminadas = supabase_delete("comandos", {
            "id": f"eq.{comando_id}",
            "dispositivo_id": f"eq.{dispositivo['id']}",
            "estado": "eq.confirmado"
        })
        if not eliminadas:
            return jsonify({"error": "Orden inexistente o no confirmada. No se pueden borrar órdenes pendientes o enviadas."}), 409
        return jsonify({"estado": "OK", "comando_id": comando_id})
    except (requests.RequestException, RuntimeError):
        app.logger.exception("Error eliminando orden")
        return jsonify({"error": "Error de Supabase"}), 502


# ============================================================
# ADMINISTRACION - CREAR COMANDOS
# ============================================================

@app.route(
    "/admin/api/comandos",
    methods=["POST"]
)
def admin_crear_comando():

    if not administrador_autenticado():

        return jsonify({
            "error": "No autorizado"
        }), 401

    if not csrf_valido():

        return jsonify({
            "error": (
                "Sesión inválida. "
                "Volvé a iniciar sesión."
            )
        }), 403

    datos = request.get_json(
        silent=True
    )

    if not isinstance(datos, dict):

        return jsonify({
            "error": "JSON inválido"
        }), 400

    tipo = datos.get("tipo")

    valor = datos.get("valor")

    if tipo == "cambiar_modo":

        if valor not in (
            "usuario",
            "investigador"
        ):

            return jsonify({
                "error": "Modo inválido"
            }), 400

    elif tipo == "nueva_prueba":

        if valor not in (None, "usuario", "investigador"):

            return jsonify({
                "error": "Modo inválido"
            }), 400

    elif tipo == "cancelar":
        if valor is not None:
            return jsonify({"error": "Cancelar no admite valor"}), 400

    elif tipo == "detener":

        # El collar se detiene después de completar su bloque actual.
        # No se modifica modo_actual hasta tener un estado de ejecución
        # explícito en la base; la orden queda pendiente hasta el ACK.
        if valor is not None:
            return jsonify({
                "error": "La orden detener no admite valor"
            }), 400

    else:

        return jsonify({
            "error": (
                "Tipo de comando inválido"
            )
        }), 400

    try:

        dispositivo = consultar_dispositivo()

        if not dispositivo:

            return jsonify({
                "error": (
                    "Dispositivo no encontrado"
                )
            }), 404

        dispositivo_id = dispositivo["id"]

        pendientes = supabase_get(
            "comandos",
            {
                "select": (
                    "id,tipo,valor,estado"
                ),
                "dispositivo_id": (
                    f"eq.{dispositivo_id}"
                ),
                "estado": (
                    "in.(pendiente,enviado)"
                ),
                "order": "id.asc",
                "limit": 100
            }
        )

        if pendientes:
            # CANCEL reemplaza cualquier comando pendiente; nunca espera al flujo normal.
            # Se conserva la última intención: la Heltec aplicará el cambio
            # cuando la prueba actual esté confirmada en Supabase.
            for anterior in pendientes:
                supabase_patch('comandos', {'id': f"eq.{anterior['id']}"},
                               {'estado': 'confirmado', 'fecha_confirmacion': fecha_utc()})

        nuevos = supabase_post(
            "comandos",
            {
                "dispositivo_id": dispositivo_id,
                "tipo": tipo,
                "valor": valor,
                "estado": "pendiente"
            }
        )

        if not nuevos:

            return jsonify({
                "error": (
                    "No se pudo crear la orden"
                )
            }), 502

        return jsonify({
            "estado": "OK",
            "comando": nuevos[0]
        }), 201

    except (
        requests.RequestException,
        RuntimeError
    ):

        app.logger.exception(
            "Error creando comando"
        )

        return jsonify({
            "error": "Error de Supabase"
        }), 502


# ============================================================
# ADMINISTRACION - DETALLE PRIVADO DE PRUEBA
# ============================================================

def _metadatos_modo_pruebas(ids):
    resultado = {}
    ids = sorted({str(i) for i in ids if str(i).isdecimal() and int(i) > 0})
    for i in range(0, len(ids), 50):
        for p in supabase_get('pruebas', {'select': '*', 'id': f"in.({','.join(ids[i:i+50])})"}):
            degradada = p.get('degradada_por_memoria') is True
            modo = p.get('modo')
            resultado[str(p['id'])] = {'modo_recibido': modo,
                'modo_original': 'investigador' if degradada else modo,
                'degradada_por_memoria': degradada}
    return resultado


@app.route(
    "/admin/api/prueba/<prueba_id>"
)
def admin_detalle_prueba(prueba_id):

    if not administrador_autenticado():

        return jsonify({
            "error": "No autorizado"
        }), 401

    try:

        if prueba_id.startswith("anterior_"):

            registros = consultar_ventanas(
                maximo=10000
            )

            _, grupos = agrupar_pruebas(
                registros
            )

            ventanas = grupos.get(
                prueba_id,
                []
            )

        else:

            if not prueba_id.isdecimal() or int(prueba_id) < 1:
                return jsonify({
                    "error": "Identificador inválido"
                }), 400

            ventanas = consultar_ventanas(
                prueba_id=prueba_id
            )

        if not ventanas:

            return jsonify({
                "error": "Prueba no encontrada"
            }), 404

        ventanas.sort(
            key=lambda r: (
                int(
                    r.get("numero_ventana")
                    or 0
                )
            )
        )

        resultado = []

        for ventana in ventanas:

            clase = ventana.get(
                "comportamiento"
            )

            try:
                clase_int = int(clase)

            except (ValueError, TypeError):
                clase_int = -1

            resultado.append({
                "numero_ventana": ventana.get(
                    "numero_ventana"
                ),
                "clase_nombre": (
                    NOMBRES[clase_int]
                    if 0 <= clase_int < 6
                    else "--"
                ),
                "latitud": ventana.get(
                    "latitud"
                ),
                "longitud": ventana.get(
                    "longitud"
                ),
                "hdop": ventana.get(
                    "hdop"
                ),
                "caracteristicas": [
                    ventana.get(
                        f"caracteristica_{i:02d}"
                    )
                    for i in range(1, 20)
                ]
            })

        # Filas ordenadas: GPS del bloque, seguido de sus ventanas.
        filas = []
        gps_por_bloque = {}
        if not prueba_id.startswith('anterior_'):
            for g in consultar_posiciones_gps(prueba_id):
                gps_por_bloque.setdefault(int(g['bloque']), g)
        for bloque in (1, 2, 3):
            grupo = [v for v in resultado if (int(v['numero_ventana']) - 1)//50 + 1 == bloque]
            if not grupo:
                continue
            g = gps_por_bloque.get(bloque)
            if g is None:
                # Compatibilidad con pruebas antiguas: GPS embebido en ventanas.
                g = next((v for v in grupo if v.get('latitud') is not None), {})
            filas.append({'tipo': 'gps', 'bloque': bloque, 'numero_ventana': None,
                         'clase_nombre': f'GPS bloque {bloque}',
                         'latitud': g.get('latitud'), 'longitud': g.get('longitud'),
                         'hdop': g.get('hdop'), 'caracteristicas': [None]*19})
            for v in grupo:
                filas.append(dict(v, tipo='ventana', latitud=None, longitud=None, hdop=None))
        return jsonify({
            "prueba_id": prueba_id,
            "modo_prueba": _metadatos_modo_pruebas([prueba_id]).get(prueba_id),
            "caracteristicas": CARACTERISTICAS,
            "ventanas": filas
        })

    except (
        requests.RequestException,
        RuntimeError
    ):

        app.logger.exception(
            "Error consultando detalle"
        )

        return jsonify({
            "error": "Error de consulta"
        }), 502


# ============================================================
# ADMINISTRACION - DETALLE AGRUPADO DE UNA HORA
# ============================================================

@app.route("/admin/api/actividades", methods=["GET"])
def admin_actividades():
    if not administrador_autenticado():
        return jsonify({"error": "No autorizado"}), 401
    try:
        fecha = request.args.get("fecha", "")
        def consultar(fecha):
            inicio, fin = rango_dia(fecha)
            desde = (inicio - timedelta(seconds=3)).astimezone(timezone.utc).isoformat()
            hasta = min(fin, datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
            filas = _filas_pruebas_paginadas("ventanas", {
                "select": "id,fecha_adquisicion,comportamiento",
                "and": f"(fecha_adquisicion.gte.{desde},fecha_adquisicion.lt.{hasta},comportamiento.gte.0,comportamiento.lte.5)"
            })
            return [{"fecha_adquisicion": v["fecha_adquisicion"], "field1": v["comportamiento"]}
                    for v in filas if v.get("fecha_adquisicion") and v.get("comportamiento") in range(6)
                    and interpretar_fecha(v["fecha_adquisicion"]) is not None
                    and interpretar_fecha(v["fecha_adquisicion"]) + timedelta(seconds=3) > inicio]
        feeds = consultar(fecha)
        if not feeds and request.args.get("ultima") == "1":
            filas = supabase_get("ventanas", {"select":"fecha_adquisicion",
                "and":f"(fecha_adquisicion.gte.2020-01-01T00:00:00+00:00,fecha_adquisicion.lte.{fecha_utc()},comportamiento.gte.0,comportamiento.lte.5)",
                "order":"fecha_adquisicion.desc", "limit":1})
            if filas:
                instante = interpretar_fecha(filas[0].get("fecha_adquisicion"))
                if instante is not None:
                    fecha = instante.astimezone(ZONA).date().isoformat()
                    feeds = consultar(fecha)
        return jsonify({"fecha":fecha,"feeds":feeds})
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    except (requests.RequestException, RuntimeError):
        app.logger.exception("Error consultando actividades de Administración")
        return jsonify({"error": "Error de consulta"}), 502


@app.route("/admin/api/hora/<clave>")
def admin_detalle_hora(clave):
    if not administrador_autenticado():
        return jsonify({"error": "No autorizado"}), 401
    try:
        inicio = inicio_de_hora(clave)
        ventanas = consultar_hora(clave)
        if not ventanas:
            return jsonify({"error": "No hay registros en esa hora"}), 404
        grupos = {}
        for ventana in ventanas:
            pid = str(ventana.get("prueba_id") or "sin_id")
            grupos.setdefault(pid, []).append(ventana)
        filas = []
        ids = []
        for pid, grupo in sorted(grupos.items(), key=lambda x: min(
            str(fecha_actividad(v) or "") for v in x[1]
        )):
            grupo.sort(key=lambda v: int(v.get("numero_ventana") or 0))
            if pid.isdecimal():
                ids.append(pid)
            gps_por_bloque = {}
            if pid.isdecimal():
                for gps in consultar_posiciones_gps(pid):
                    gps_por_bloque.setdefault(int(gps["bloque"]), gps)
            for bloque in sorted({
                int(v.get("numero_bloque") or
                    (int(v.get("numero_ventana") or 1) - 1)//50 + 1)
                for v in grupo
            }):
                subset = [v for v in grupo if int(
                    v.get("numero_bloque") or
                    (int(v.get("numero_ventana") or 1) - 1)//50 + 1
                ) == bloque]
                if not subset:
                    continue
                gps = gps_por_bloque.get(bloque)
                if gps is None:
                    gps = next((v for v in subset if v.get("latitud") is not None), {})
                filas.append({
                    "tipo": "gps", "prueba_id": pid, "bloque": bloque,
                    "numero_ventana": None,
                    "clase_nombre": f"GPS bloque {bloque}",
                    "latitud": gps.get("latitud"),
                    "longitud": gps.get("longitud"),
                    "hdop": gps.get("hdop"),
                    "fecha_gps": gps.get("fecha_gps"),
                    "fecha_hora": fecha_local(gps.get("fecha_gps")),
                    "caracteristicas": [None] * len(CARACTERISTICAS)
                })
                for v in subset:
                    try:
                        clase = int(v.get("comportamiento"))
                    except (TypeError, ValueError):
                        clase = -1
                    filas.append({
                        "tipo": "ventana", "prueba_id": pid,
                        "numero_ventana": v.get("numero_ventana"),
                        "clase_nombre": NOMBRES[clase] if 0 <= clase < len(NOMBRES) else "--",
                        "fecha_hora": fecha_local(fecha_actividad(v)),
                        "latitud": None, "longitud": None, "hdop": None,
                        "caracteristicas": [v.get(f"caracteristica_{i:02d}")
                                            for i in range(1, len(CARACTERISTICAS) + 1)]
                    })
        return jsonify({
            "hora": f"{inicio:%d/%m/%Y %H}:00–{inicio:%H}:59",
            "caracteristicas": CARACTERISTICAS,
            "pruebas_ids": ids,
            "modos_pruebas": _metadatos_modo_pruebas(ids),
            "ventanas": filas
        })
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    except (requests.RequestException, RuntimeError):
        app.logger.exception("Error consultando hora %s", clave)
        return jsonify({"error": "Error de consulta"}), 502


# ============================================================
# ADMINISTRACION - ELIMINAR PRUEBA COMPLETA
# ============================================================

@app.route("/admin/api/hora/<clave>/ventanas-antiguas", methods=["DELETE"])
def admin_eliminar_ventanas_antiguas(clave):
    """Eliminar exclusivamente ventanas legadas sin prueba_id de la hora elegida."""
    if not administrador_autenticado():
        return jsonify({"error": "No autorizado"}), 401
    if not csrf_valido():
        return jsonify({"error": "Sesión inválida. Volvé a iniciar sesión."}), 403
    try:
        inicio = inicio_de_hora(clave)
        fin = inicio + timedelta(hours=1)
        cuerpo = request.get_json(silent=True)
        cantidad = cuerpo.get("cantidad") if isinstance(cuerpo, dict) else None
        if type(cantidad) is not int or cantidad < 1:
            return jsonify({"error": "Cantidad inválida"}), 400
        filtros = {"prueba_id": "is.null", "or": _intervalo_utc(inicio, fin)}
        filas = _filas_pruebas_paginadas("ventanas", dict(filtros, select="id"))
        ids = sorted({int(v["id"]) for v in filas})
        if len(ids) != cantidad:
            return jsonify({"error": "La cantidad de ventanas cambió. Actualizá la tabla y volvé a confirmar."}), 409
        eliminadas = 0
        for i in range(0, len(ids), 100):
            lote = ids[i:i+100]
            borradas = supabase_delete("ventanas", dict(filtros, id=f"in.({','.join(map(str, lote))})"))
            eliminadas += len(borradas)
        if eliminadas != cantidad:
            return jsonify({"error": f"Se eliminaron {eliminadas} de {cantidad} ventanas. Actualizá la tabla antes de reintentar."}), 409
        return jsonify({"estado": "OK", "ventanas_eliminadas": eliminadas})
    except ValueError:
        return jsonify({"error": "Hora inválida"}), 400
    except (requests.RequestException, RuntimeError):
        app.logger.exception("Error eliminando ventanas antiguas de %s", clave)
        return jsonify({"error": "Error eliminando ventanas antiguas. Actualizá la tabla antes de reintentar."}), 502


@app.route("/admin/api/hora/<clave>", methods=["DELETE"])
def admin_eliminar_hora_completa(clave):
    """Borra las pruebas completas asignadas a la hora de inicio y el legado de esa hora."""
    if not administrador_autenticado():
        return jsonify({"error": "No autorizado"}), 401
    if not csrf_valido():
        return jsonify({"error": "Sesión inválida. Volvé a iniciar sesión."}), 403
    try:
        inicio = inicio_de_hora(clave)
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    cuerpo = request.get_json(silent=True)
    if not isinstance(cuerpo, dict):
        return jsonify({"error": "Confirmación inválida"}), 400
    ids_confirmados = cuerpo.get("pruebas_ids")
    antiguas_confirmadas = cuerpo.get("ventanas_sin_prueba")
    cantidad_confirmada = cuerpo.get("cantidad")
    if (not isinstance(ids_confirmados, list)
        or any(not isinstance(pid, str) or not re.fullmatch(r"[1-9][0-9]*", pid) for pid in ids_confirmados)
        or len(set(ids_confirmados)) != len(ids_confirmados)
        or type(antiguas_confirmadas) is not int or antiguas_confirmadas < 0
        or type(cantidad_confirmada) is not int or cantidad_confirmada < 1):
        return jsonify({"error": "Confirmación inválida"}), 400
    eliminadas = ventanas_eliminadas = gps_eliminadas = 0
    try:
        # La selección siempre se reconstruye en el servidor; no se confía en IDs del cliente.
        fin = inicio + timedelta(hours=1)
        filas = consultar_hora(clave)
        ids = sorted({str(v["prueba_id"]) for v in filas if v.get("prueba_id") is not None}, key=int)
        antiguas = sorted({int(v["id"]) for v in filas if v.get("prueba_id") is None})
        if (set(ids) != set(ids_confirmados) or len(antiguas) != antiguas_confirmadas
            or len(filas) != cantidad_confirmada):
            return jsonify({"error": "Los datos de la hora cambiaron. Actualizá la tabla y volvé a confirmar."}), 409
        # Comprobar TODOS los padres antes de efectuar ningún borrado.
        dispositivo = consultar_dispositivo() if ids else None
        if ids and not dispositivo:
            return jsonify({"error": "Dispositivo no encontrado"}), 404
        for i in range(0, len(ids), 50):
            lote = ids[i:i+50]
            padres = _filas_pruebas_paginadas("pruebas", {
                "select": "id,dispositivo_id,estado", "id": f"in.({','.join(lote)})"
            })
            if (set(str(p["id"]) for p in padres) != set(lote) or
                any(str(p.get("dispositivo_id")) != str(dispositivo["id"]) for p in padres)):
                return jsonify({"error": "Hay pruebas que no pertenecen al dispositivo o ya no existen. No se borraron datos."}), 409
            if any(p.get("estado") == "en_curso" for p in padres):
                return jsonify({"error": "Hay una prueba en curso. No se borraron datos de esta hora."}), 409
        # Igual alcance y orden de borrado que el endpoint individual.
        for pid in ids:
            gps_eliminadas += len(supabase_delete("posiciones_gps", {"prueba_id": f"eq.{pid}"}))
            ventanas_eliminadas += len(supabase_delete("ventanas", {"prueba_id": f"eq.{pid}"}))
            padre = supabase_delete("pruebas", {"id": f"eq.{pid}", "dispositivo_id": f"eq.{dispositivo['id']}"})
            if len(padre) != 1:
                raise RuntimeError("No se pudo eliminar el registro padre")
            eliminadas += 1
        filtros = {"prueba_id": "is.null", "or": _intervalo_utc(inicio, fin)}
        for i in range(0, len(antiguas), 100):
            lote = antiguas[i:i+100]
            borradas = supabase_delete("ventanas", dict(filtros, id=f"in.({','.join(map(str, lote))})"))
            ventanas_eliminadas += len(borradas)
            if len(borradas) != len(lote):
                raise RuntimeError("La cantidad de ventanas antiguas cambió durante el borrado")
        return jsonify({"estado": "OK", "pruebas_eliminadas": eliminadas,
                        "ventanas_eliminadas": ventanas_eliminadas, "posiciones_gps_eliminadas": gps_eliminadas})
    except (requests.RequestException, RuntimeError, ValueError):
        app.logger.exception("Error eliminando hora completa %s", clave)
        return jsonify({"error": (f"No se completó el borrado de la hora. Eliminadas confirmadas: {eliminadas} pruebas, "
                                  f"{ventanas_eliminadas} ventanas y {gps_eliminadas} posiciones GPS. "
                                  "Actualizá la tabla antes de reintentar.")}), 502


@app.route("/admin/api/prueba/<prueba_id>", methods=["DELETE"])
def admin_eliminar_prueba(prueba_id):
    if not administrador_autenticado():
        return jsonify({"error": "No autorizado"}), 401
    if not csrf_valido():
        return jsonify({"error": "Sesión inválida. Volvé a iniciar sesión."}), 403
    if not prueba_id.isdecimal() or int(prueba_id) < 1:
        return jsonify({"error": "Solo se pueden eliminar pruebas con ID numérico"}), 400

    try:
        dispositivo = consultar_dispositivo()
        if not dispositivo:
            return jsonify({"error": "Dispositivo no encontrado"}), 404
        pruebas = supabase_get("pruebas", {
            "select": "id,dispositivo_id,estado", "id": f"eq.{prueba_id}", "limit": 1
        })
        if not pruebas or str(pruebas[0].get("dispositivo_id")) != str(dispositivo["id"]):
            return jsonify({"error": "Prueba no encontrada"}), 404
        if pruebas[0].get("estado") == "en_curso":
            return jsonify({"error": "No se puede borrar una prueba en curso"}), 409

        # El orden respeta las referencias foráneas a pruebas.
        # Si alguna operación falla, el servidor responde error y se puede reintentar.
        gps_borrados = supabase_delete("posiciones_gps", {"prueba_id": f"eq.{prueba_id}"})
        ventanas_borradas = supabase_delete("ventanas", {"prueba_id": f"eq.{prueba_id}"})
        padre_borrado = supabase_delete("pruebas", {
            "id": f"eq.{prueba_id}", "dispositivo_id": f"eq.{dispositivo['id']}"
        })
        if len(padre_borrado) != 1:
            raise RuntimeError("No se pudo eliminar el registro padre")
        return jsonify({
            "estado": "OK", "prueba_id": int(prueba_id),
            "ventanas_eliminadas": len(ventanas_borradas),
            "posiciones_gps_eliminadas": len(gps_borrados)
        })
    except (requests.RequestException, RuntimeError):
        app.logger.exception("Error eliminando prueba %s", prueba_id)
        return jsonify({"error": "Error eliminando prueba en Supabase"}), 502


# ============================================================
# PAGINA WEB PUBLICA
# ============================================================

HTML = """<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="UTF-8">
<meta
    name="viewport"
    content="width=device-width,initial-scale=1"
>
<title>Monitoreo Caprino</title>
<link
    rel="stylesheet"
    href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css"
>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4/dist/chart.umd.min.js"></script>
<style>
{{ css | safe }}
</style>
</head>
<body>
<header>
<img
    src="{{ logo_unco }}"
    alt="Universidad Nacional del Comahue"
    onerror="this.style.display='none'"
>
<h1>
Sistema de Geolocalización y Monitoreo Caprino
</h1>
<p>
<a href="/admin">Administración</a>
</p>
</header>
<main>
<!-- ===================================================== -->
<!-- FILTROS -->
<!-- ===================================================== -->
<div class="tarjeta">
<div class="controles">
<strong>Período</strong>
<select
    id="periodo"
    onchange="cambioPeriodo()"
>
<option value="1h">
Última hora
</option>
<option value="24h" selected>
Últimas 24 horas
</option>
<option value="personalizado">Histórico</option>
</select>
<input
    type="date"
    id="fechaHistorica"
    style="display:none"
    onchange="rutaCentrada=false;actualizar()"
    aria-label="Fecha de consulta"
>
<div id="horasPersonalizadas" style="display:none;align-items:center;gap:10px;flex-wrap:wrap">
    <label for="horaDesde">Desde</label>
    <input type="time" id="horaDesde" value="08:00" step="60" onchange="rutaCentrada=false;actualizar()">
    <label for="horaHasta">Hasta</label>
    <input type="time" id="horaHasta" value="10:00" step="60" onchange="rutaCentrada=false;actualizar()">
</div>
<button onclick="rutaCentrada=false;actualizar()">
Actualizar
</button>
<span
    class="suave"
    id="estado"
>
Actualizando...
</span>
</div>
</div>
<!-- ===================================================== -->
<!-- RECORRIDO GPS: INICIO, FIN Y POSICIONES -->
<!-- ===================================================== -->
<div class="tarjeta">
<h2>Recorrido GPS</h2>
<div class="controles" data-map-panel="trayecto">
<button data-fuente="mapbox" onclick="cambiarMapaTrayecto('mapbox')">Satélite (Mapbox)</button>
<button data-fuente="google" onclick="cambiarMapaTrayecto('google')">Satélite (Google)</button>
</div>
<div id="estadoFuenteTrayecto" class="suave estado-fuente-mapa" role="status"></div>
<div class="contenedor-mapa-trayecto">
    <div id="mapaTrayecto"></div>
    <div id="mapaTrayectoGoogle" class="mapa-google"></div>
    <div id="escalaTiempoTrayecto" class="escala-tiempo-trayecto" style="display:none">
        <div class="titulo-escala-trayecto">Hora GPS</div>
        <div class="cuerpo-escala-trayecto">
            <div class="barra-escala-trayecto"></div>
            <div class="etiquetas-escala-trayecto">
                <span id="horaTrayecto100">--</span>
                <span id="horaTrayecto75">--</span>
                <span id="horaTrayecto50">--</span>
                <span id="horaTrayecto25">--</span>
                <span id="horaTrayecto0">--</span>
            </div>
        </div>
        <div id="avisoHoraFaltanteTrayecto" class="aviso-hora-faltante" style="display:none">Gris: sin hora GPS</div>
    </div>
</div>
<div id="sinDatosTrayecto" style="display:none">Sin posiciones GPS para el período seleccionado.</div>
<div class="ultima-ubicacion-gps">
    <p>Latitud: <strong id="latitud">--</strong>&nbsp;&nbsp; Longitud: <strong id="longitud">--</strong></p>
    <p>Fecha y hora del último GPS del período: <strong id="fechaGPS">--</strong></p>
    <p>Inicio de esa prueba: <strong id="fechaInicioPruebaGPS">--</strong></p>
</div>
</div>
<!-- ===================================================== -->
<!-- ULTIMO COMPORTAMIENTO -->
<!-- ===================================================== -->
<div class="grilla">
<div class="tarjeta">
<div class="suave">
ÚLTIMO COMPORTAMIENTO
</div>
<div
    class="valor"
    id="comportamiento"
>
--
</div>
</div>
<div class="tarjeta">
<div class="suave">
ÚLTIMA ACTUALIZACIÓN
</div>
<div
    class="valor"
    id="fecha"
>
--
</div>
</div>
</div>
<!-- ===================================================== -->
<!-- GRAFICOS -->
<!-- ===================================================== -->
<div class="grilla">
<div class="tarjeta">
<h2>Distribución de actividades</h2>
<canvas id="graficoActividad"></canvas>
</div>
<div class="tarjeta">
<h2>Conteo de actividades</h2>
<p>
Quieto:
<strong id="c0">0 (0,0 %)</strong>
</p>
<p>
Alimentándose:
<strong id="c1">0 (0,0 %)</strong>
</p>
<p>
Caminando:
<strong id="c2">0 (0,0 %)</strong>
</p>
<p>
Movimiento rápido:
<strong id="c3">0 (0,0 %)</strong>
</p>
<p>
No identificado:
<strong id="c4">0 (0,0 %)</strong>
</p>
<p>
Condición confusa:
<strong id="c5">0 (0,0 %)</strong>
</p>
</div>
</div>
<!-- ===================================================== -->
<!-- ANALISIS DEL PERIODO SELECCIONADO -->
<!-- ===================================================== -->
<div class="tarjeta" id="seccionAnalisisPruebas">
    <h2>Análisis de actividad y desplazamiento</h2>
    <div class="analisis-grilla">
        <section class="analisis-panel">
            <h3>Tiempo por actividad</h3>
            <div id="tiempoTotalAnalisis" class="analisis-dato">--</div>
            <div id="barrasTiempoAnalisis"></div>
        </section>
        <section class="analisis-panel">
            <h3>Distancia GPS estimada</h3>
            <div id="distanciaGpsEstimadaAnalisis" class="analisis-dato">--</div>
        </section>
        <section class="analisis-panel">
            <h3>Transiciones entre actividades</h3>
            <div id="totalTransicionesAnalisis" class="analisis-dato">--</div>
            <div id="listaTransicionesAnalisis" class="analisis-transiciones"></div>
        </section>
    </div>
</div>
<!-- ===================================================== -->
<!-- LISTADO DE PRUEBAS -->
<!-- ===================================================== -->
<div class="tarjeta">
<h2>Pruebas registradas</h2>
<p id="estadoDescargasDiarias" class="suave" role="status" hidden></p>
<div class="tabla">
<table>
<thead>
<tr>
<th>Fecha (Argentina)</th>
<th>Pruebas</th>
<th>Ventanas</th>
<th>Comportamiento predominante</th>
<th>Descarga</th>
</tr>
</thead>
<tbody id="tablaPruebas"></tbody>
</table>
</div>
</div>
</main>
<footer>
<div>
Diseño: Ignacio Valentín Dutsch Parada
</div>
<img
    src="{{ logo_boca }}"
    alt="Boca Juniors"
    onerror="this.style.display='none'"
>
</footer>
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<script>
// ============================================================
// VARIABLES
// ============================================================
const nombres = [
    "Quieto",
    "Alimentándose",
    "Caminando",
    "Movimiento rápido",
    "No identificado",
    "Condición confusa"
];
const colores = [
    "#3b82f6", // Quieto: azul
    "#22a06b", // Alimentándose: verde
    "#facc15", // Caminando: amarillo
    "#fb923c", // Movimiento rápido: naranja
    "#a78bfa", // No identificado: violeta
    "#f472b6"  // Condición confusa: rosa
];
let registros = [];
let registrosEnTrayecto = [];
let rutaCentrada = false;
let capaLineasTrayecto = null;
let capaFlechasTrayecto = null;
let capaMarcadoresTrayecto = null;
// ============================================================
// SELECCION DE CARTOGRAFIA: MAPBOX Y GOOGLE
// ============================================================
// Son tokens destinados al navegador, no credenciales de Supabase.
const MAPBOX_PUBLIC_TOKEN = {{ mapbox_public_token | tojson }};
const GOOGLE_MAPS_API_KEY = {{ google_maps_api_key | tojson }};
const centroInicial = [-37.38, -70.27];
const mapaTrayecto = L.map("mapaTrayecto").setView(centroInicial, 10);
function capaMapbox() {
    if (!MAPBOX_PUBLIC_TOKEN) return null;
    // Static Tiles API: compatible con Leaflet y los estilos Mapbox Studio.
    // satellite-v9 es el estilo satelital clásico; @2x mejora nitidez.
    // Usamos tiles/256 para mantener la escala de zoom de Leaflet.
    return L.tileLayer(
        'https://api.mapbox.com/styles/v1/mapbox/satellite-v9/tiles/256/'
            + '{z}/{x}/{y}@2x?access_token='
            + encodeURIComponent(MAPBOX_PUBLIC_TOKEN),
        {
            tileSize: 256,
            maxZoom: 22,
            attribution: 'Imágenes © <a href="https://www.mapbox.com/about/maps/">Mapbox</a>, Maxar'
        }
    );
}
const capasTrayecto = {
    mapbox: capaMapbox()
};
// Iniciar con Mapbox Satélite si hay token; sin token, mostrar el aviso.
const fuenteInicial = MAPBOX_PUBLIC_TOKEN ? 'mapbox' : null;
if (fuenteInicial) capasTrayecto[fuenteInicial].addTo(mapaTrayecto);
capaLineasTrayecto = L.layerGroup().addTo(mapaTrayecto);
capaFlechasTrayecto = L.layerGroup().addTo(mapaTrayecto);
capaMarcadoresTrayecto = L.layerGroup().addTo(mapaTrayecto);
mapaTrayecto.on('zoomend', () => {
    dibujarMarcadoresTrayecto();
    dibujarFlechasTrayecto();
});
let fuenteTrayecto = fuenteInicial;
let promesaGoogle = null;
const mapasGoogle = {trayecto: null};
const objetosGoogle = {trayecto: []};
let flechasGoogleTrayecto = [];
const solicitudesFuente = {trayecto: 0};
function mensajeFuente(panel, mensaje) {
    document.getElementById('estadoFuenteTrayecto').textContent = mensaje;
}
function marcarFuente(panel, tipo) {
    document.querySelectorAll('[data-map-panel="' + panel + '"] [data-fuente]')
        .forEach(boton => boton.classList.toggle('mapa-fuente-activa',
            boton.dataset.fuente === tipo));
}
// Google se representa en su propio mapa oficial, no extrayendo mosaicos
// ni usando servidores de teselas de terceros.
function cargarAPIMapsGoogle() {
    if (window.google && google.maps && google.maps.Map) return Promise.resolve();
    if (!GOOGLE_MAPS_API_KEY) {
        return Promise.reject(new Error(
            'Google requiere GOOGLE_MAPS_API_KEY en Environment de Render.'));
    }
    if (promesaGoogle) return promesaGoogle;
    promesaGoogle = new Promise((resolve, reject) => {
        let completada = false;
        const finalizar = (error) => {
            if (completada) return;
            completada = true;
            if (error) {promesaGoogle = null; reject(error);}
            else resolve();
        };
        const nombreCallback = '__pipGoogleMapsPreparado';
        window[nombreCallback] = () => {
            delete window[nombreCallback];
            finalizar(null);
        };
        const etiqueta = document.createElement('script');
        etiqueta.async = true;
        etiqueta.src = 'https://maps.googleapis.com/maps/api/js?key='
            + encodeURIComponent(GOOGLE_MAPS_API_KEY)
            + '&v=weekly&loading=async&callback=' + nombreCallback;
        etiqueta.onerror = () => finalizar(new Error('No se pudo cargar Google Maps.'));
        window.gm_authFailure = () => finalizar(new Error(
            'Google rechazó la clave. Revisá API, facturación y dominio autorizado.'));
        setTimeout(() => finalizar(new Error(
            'Google Maps no respondió. Revisá la API y su clave.')), 20000);
        document.head.appendChild(etiqueta);
    });
    return promesaGoogle;
}
function limpiarGoogle(panel) {
    for (const objeto of objetosGoogle[panel]) objeto.setMap(null);
    objetosGoogle[panel] = [];
}
function agregarGoogle(panel, objeto) {
    objetosGoogle[panel].push(objeto);
    return objeto;
}
function posicionGoogle(lat, lon) {
    return {lat: Number(lat), lng: Number(lon)};
}
function abrirPopupGoogle(panel, marcador, registro) {
    const mapGoogle = mapasGoogle[panel];
    const info = new google.maps.InfoWindow({content:
        contenidoPopupTrayecto(registro)});
    marcador.addListener('click', () => info.open({map: mapGoogle, anchor: marcador}));
}
function marcadorGoogle(panel, registro, posicion, color, etiqueta) {
    const icono = {
        path: google.maps.SymbolPath.CIRCLE,
        scale: etiqueta ? 16 : 7, fillColor: color, fillOpacity: 0.95,
        strokeColor: '#ffffff', strokeWeight: 2
    };
    const opciones = {map: mapasGoogle[panel], position: posicion, icon: icono};
    if (etiqueta) opciones.label = {text: String(etiqueta), color: '#ffffff',
        fontWeight: 'bold', fontSize: '12px'};
    const marca = agregarGoogle(panel, new google.maps.Marker(opciones));
    if (registro) abrirPopupGoogle(panel, marca, registro);
    return marca;
}
// Filtrar únicamente marcadores: priorizar la posición GPS más reciente.
// Comparar con los marcadores retenidos, no con puntos descartados:
// evita que una cadena de posiciones cercanas oculte un desplazamiento largo.
function indicesMarcadoresGPS(datos, toleranciaMetros = 3) {
    const retenidos = [];
    for (let i = datos.length - 1; i >= 0; i--) {
        const punto = [Number(datos[i].field2), Number(datos[i].field3)];
        const cercano = retenidos.some(j => distancia(punto, [
            Number(datos[j].field2), Number(datos[j].field3)
        ]) <= toleranciaMetros);
        if (!cercano) retenidos.push(i);
    }
    return retenidos.reverse();
}
// Las flechas son independientes del trayecto y no alteran los datos GPS.
// Omitir tramos cortos a la escala actual para evitar saturar el mapa.
function fraccionesFlechasTrayecto(longitudPixeles) {
    if (!Number.isFinite(longitudPixeles) || longitudPixeles < 55) return [];
    const cantidad = Math.min(12, Math.max(1, Math.floor(longitudPixeles / 120)));
    return Array.from({length: cantidad}, (_, i) => (i + 1) / (cantidad + 1));
}
function dibujarFlechasGoogleTrayecto() {
    for (const flecha of flechasGoogleTrayecto) flecha.setMap(null);
    flechasGoogleTrayecto = [];
    const mapa = mapasGoogle.trayecto;
    if (!mapa) return;
    const proyeccion = mapa.getProjection();
    const zoom = mapa.getZoom();
    if (!proyeccion || !Number.isFinite(zoom)) return;
    const datos = indicesMarcadoresGPS(registrosEnTrayecto).map(i => registrosEnTrayecto[i]);
    const factor = Math.pow(2, zoom);
    for (let i = 1; i < datos.length; i++) {
        const a = posicionGoogle(datos[i - 1].field2, datos[i - 1].field3);
        const b = posicionGoogle(datos[i].field2, datos[i].field3);
        const p = proyeccion.fromLatLngToPoint(new google.maps.LatLng(a.lat, a.lng));
        const q = proyeccion.fromLatLngToPoint(new google.maps.LatLng(b.lat, b.lng));
        if (!p || !q) continue;
        const dx = Math.min(Math.abs(q.x - p.x), Math.abs(256 - Math.abs(q.x - p.x)));
        const posiciones = fraccionesFlechasTrayecto(Math.hypot(dx, q.y - p.y) * factor);
        if (!posiciones.length) continue;
        // Símbolos nativos de Google, orientados automáticamente de a hacia b.
        // La línea auxiliar es transparente: solo se muestran las flechas.
        const flecha = new google.maps.Polyline({
            map: mapa, path: [a, b], strokeOpacity: 0, strokeWeight: 0,
            clickable: false, zIndex: 10,
            icons: posiciones.map(f => ({
                icon: {path: google.maps.SymbolPath.FORWARD_OPEN_ARROW,
                    scale: 2.4, strokeColor: '#ffffff', strokeOpacity: 1,
                    strokeWeight: 2}, offset: (f * 100) + '%'
            }))
        });
        flechasGoogleTrayecto.push(flecha);
    }
}
function dibujarMarcadoresGoogle(panel, datos, colorPorRegistro) {
    if (!mapasGoogle[panel] || !datos.length) return;
    for (const i of indicesMarcadoresGPS(datos)) {
        const r = datos[i];
        marcadorGoogle(panel, r, posicionGoogle(r.field2, r.field3),
            colorPorRegistro(r));
    }
}
function dibujarGoogleTrayecto() {
    if (!mapasGoogle.trayecto) return;
    limpiarGoogle('trayecto');
    const registros = indicesMarcadoresGPS(registrosEnTrayecto)
        .map(i => registrosEnTrayecto[i]);
    for (let i = 1; i < registros.length; i++) {
        const anterior = registros[i - 1], actual = registros[i];
        const real0 = milisegundosGPS(anterior), real1 = milisegundosGPS(actual);
        // Unir exclusivamente los marcadores retenidos; conservar el estilo temporal.
        const consecutivos = intervaloGPSAdmisible(anterior, actual) &&
            Number.isInteger(Number(anterior.bloque)) &&
            Number(actual.bloque) === Number(anterior.bloque) + 1;
        const reales = Number.isFinite(real0) && Number.isFinite(real1);
        const a = posicionGoogle(anterior.field2, anterior.field3);
        const b = posicionGoogle(actual.field2, actual.field3);
        const partes = reales ? 16 : 1;
        for (let j = 0; j < partes; j++) {
            const f = j / partes, g = (j + 1) / partes;
            const interpolar = t => ({lat: a.lat + (b.lat - a.lat) * t,
                lng: a.lng + (b.lng - a.lng) * t});
            const color = colorHoraGPS(reales ? real0 + (real1 - real0) * (f + g)/2 : NaN);
            const punteado = !(consecutivos && reales);
            const opciones = {map: mapasGoogle.trayecto,
                path: [interpolar(f), interpolar(g)], strokeColor: color,
                strokeWeight: 5, strokeOpacity: punteado ? 0 : 0.96};
            if (punteado) {
                opciones.icons = [{icon: {path: 'M 0,-1 0,1', strokeColor: color,
                    strokeOpacity: 0.96, scale: 3}, offset: '0', repeat: '13px'}];
            }
            agregarGoogle('trayecto', new google.maps.Polyline(opciones));
        }
    }
    dibujarFlechasGoogleTrayecto();
    dibujarMarcadoresGoogle('trayecto', registrosEnTrayecto, colorRegistroTrayecto);
}
function crearGoogleSiNecesario(panel) {
    if (mapasGoogle[panel]) return mapasGoogle[panel];
    const leaflet = mapaTrayecto;
    const elemento = document.getElementById('mapaTrayectoGoogle');
    const centro = leaflet.getCenter();
    const mapaNuevo = new google.maps.Map(elemento, {
        center: posicionGoogle(centro.lat, centro.lng), zoom: leaflet.getZoom(),
        mapTypeId: 'satellite', mapTypeControl: false,
        streetViewControl: false, fullscreenControl: false,
        gestureHandling: 'greedy'
    });
    mapasGoogle[panel] = mapaNuevo;
    mapaNuevo.addListener('zoom_changed', dibujarFlechasGoogleTrayecto);
    mapaNuevo.addListener('projection_changed', dibujarFlechasGoogleTrayecto);
    return mapaNuevo;
}
async function cambiarFuenteMapa(panel, tipo) {
    const solicitudActual = ++solicitudesFuente[panel];
    const leaflet = mapaTrayecto;
    const capas = capasTrayecto;
    const elementoGoogle = document.getElementById('mapaTrayectoGoogle');
    const elementoLeaflet = document.getElementById('mapaTrayecto');
    const esGoogle = tipo === 'google';
    if (tipo === 'mapbox' && !capas[tipo]) {
        mensajeFuente(panel, 'Mapbox: configurá MAPBOX_PUBLIC_TOKEN en Render → Environment.');
        return;
    }
    if (esGoogle) {
        if (!GOOGLE_MAPS_API_KEY) {
            mensajeFuente(panel, 'Google: configurá GOOGLE_MAPS_API_KEY en Render → Environment.');
            return;
        }
        mensajeFuente(panel, 'Cargando satélite de Google...');
        try {
            await cargarAPIMapsGoogle();
            if (solicitudActual !== solicitudesFuente[panel]) return;
            elementoGoogle.style.display = 'block';
            elementoLeaflet.style.visibility = 'hidden';
            const googleMapa = crearGoogleSiNecesario(panel);
            const centro = leaflet.getCenter();
            googleMapa.setCenter(posicionGoogle(centro.lat, centro.lng));
            googleMapa.setZoom(leaflet.getZoom());
            dibujarGoogleTrayecto();
            fuenteTrayecto = tipo;
            marcarFuente(panel, tipo);
            mensajeFuente(panel, 'Satélite (Google)');
        } catch (error) {
            if (solicitudActual !== solicitudesFuente[panel]) return;
            elementoGoogle.style.display = 'none';
            elementoLeaflet.style.visibility = 'visible';
            mensajeFuente(panel, error.message);
        }
        return;
    }
    // Conservar el mismo encuadre al volver desde Google a Leaflet.
    if (elementoGoogle.style.display === 'block' && mapasGoogle[panel]) {
        const centro = mapasGoogle[panel].getCenter();
        leaflet.setView([centro.lat(), centro.lng()], mapasGoogle[panel].getZoom(),
            {animate: false});
    }
    elementoGoogle.style.display = 'none';
    elementoLeaflet.style.visibility = 'visible';
    Object.values(capas).forEach(capa => {
        if (capa && leaflet.hasLayer(capa)) leaflet.removeLayer(capa);
    });
    if (!capas[tipo]) {
        mensajeFuente(panel, 'Fuente de mapa no disponible.');
        return;
    }
    capas[tipo].addTo(leaflet);
    leaflet.invalidateSize();
    fuenteTrayecto = tipo;
    dibujarMarcadoresTrayecto();
    dibujarFlechasTrayecto();
    marcarFuente(panel, tipo);
    mensajeFuente(panel, 'Satélite (Mapbox)');
}
function cambiarMapaTrayecto(tipo) {return cambiarFuenteMapa('trayecto', tipo);}
marcarFuente('trayecto', fuenteInicial);
if (!fuenteInicial) {
    mensajeFuente('trayecto', 'Mapbox: configurá MAPBOX_PUBLIC_TOKEN en Render → Environment.');
}
// ============================================================
// GRAFICO DE ACTIVIDADES
// ============================================================
const grafico = new Chart(
    document.getElementById(
        "graficoActividad"
    ),
    {
        type: "doughnut",
        data: {
            labels: nombres,
            datasets: [
                {
                    data: [0, 0, 0, 0, 0, 0],
                    backgroundColor: colores
                }
            ]
        },
        options: {
            responsive: true,
            plugins: {
                legend: {
                    labels: {
                        color: "white"
                    }
                }
            }
        }
    }
);
// ============================================================
// FUNCIONES GPS
// ============================================================
function gpsValido(registro) {
    if (
        registro.field2 == null
        || registro.field3 == null
    ) {
        return false;
    }
    const lat = Number(
        registro.field2
    );
    const lon = Number(
        registro.field3
    );
    return (
        Number.isFinite(lat)
        && Number.isFinite(lon)
        && lat >= -90
        && lat <= 90
        && lon >= -180
        && lon <= 180
        && !(lat === 0 && lon === 0)
    );
}
function distancia(a, b) {
    const rad = Math.PI / 180;
    const dLat = (
        b[0] - a[0]
    ) * rad;
    const dLon = (
        b[1] - a[1]
    ) * rad;
    const x = (
        Math.sin(dLat / 2) ** 2
        + Math.cos(a[0] * rad)
        * Math.cos(b[0] * rad)
        * Math.sin(dLon / 2) ** 2
    );
    return (
        6371000
        * 2
        * Math.atan2(
            Math.sqrt(x),
            Math.sqrt(1 - x)
        )
    );
}
// Para el estilo del mapa se conserva la distinción de tramos dentro
// de una misma prueba y con un intervalo no mayor a 45 minutos.
function intervaloGPSAdmisible(a, b) {
    if (a.prueba_id == null || b.prueba_id == null ||
        String(a.prueba_id) !== String(b.prueba_id)) return false;
    const ta = Date.parse(a.fecha_gps || a.created_at);
    const tb = Date.parse(b.fecha_gps || b.created_at);
    return Number.isFinite(ta) && Number.isFinite(tb) &&
        tb >= ta && tb - ta <= 45 * 60 * 1000;
}
function agruparGPSPorPrueba(datos) {
    const grupos = new Map();
    for (const r of datos) {
        if (r.prueba_id == null) continue;
        const id = String(r.prueba_id);
        if (!grupos.has(id)) grupos.set(id, []);
        grupos.get(id).push(r);
    }
    for (const grupo of grupos.values()) grupo.sort((a, b) =>
        Number(a.bloque || 0) - Number(b.bloque || 0) ||
        (Date.parse(a.fecha_gps || a.created_at) || 0) -
        (Date.parse(b.fecha_gps || b.created_at) || 0));
    return [...grupos.values()];
}
// ============================================================
// CAMBIO DE PERIODO
// ============================================================
function mostrarControlesHistorico() {
    const historico = document.getElementById("periodo").value === "personalizado";
    document.getElementById("fechaHistorica").style.display = historico ? "inline-block" : "none";
    document.getElementById("horasPersonalizadas").style.display = historico ? "flex" : "none";
}
function cambioPeriodo() {
    rutaCentrada = false;
    mostrarControlesHistorico();
    actualizar();
}
function parametrosPeriodoPublico() {
    const periodo = document.getElementById("periodo").value;
    const params = new URLSearchParams({periodo});
    if (periodo === "personalizado") {
        const fecha = document.getElementById("fechaHistorica").value;
        if (!fecha) throw new Error("Seleccioná una fecha");
        params.set("fecha", fecha);
        const desde = document.getElementById("horaDesde").value;
        const hasta = document.getElementById("horaHasta").value;
        if (!desde || !hasta) throw new Error("Seleccioná las dos horas");
        if (desde === hasta && desde !== "00:00") throw new Error("Las horas deben ser distintas");
        params.set("desde", desde);
        params.set("hasta", hasta);
    }
    return params;
}
// ============================================================
// INFORMACION DE CADA POSICION GPS
// ============================================================
// fecha_gps llega de la fecha UTC adquirida por el módulo GNSS.
// No usar created_at (hora de Supabase) para afirmar la hora de adquisición.
// En mediciones históricas sin timestamp se muestra "--".
function fechaRegistroGPS(valor) {
    if (!valor) return "--";
    const fecha = new Date(valor);
    if (Number.isNaN(fecha.getTime())) return "--";
    return fecha.toLocaleTimeString("es-AR", {
        timeZone: "America/Argentina/Buenos_Aires",
        hour: "2-digit",
        minute: "2-digit",
        hour12: false
    });
}
function diaRegistroGPS(valor) {
    if (!valor) return "--";
    const fecha = new Date(valor);
    if (Number.isNaN(fecha.getTime())) return "--";
    return fecha.toLocaleDateString("es-AR", {
        timeZone: "America/Argentina/Buenos_Aires",
        day: "2-digit",
        month: "2-digit",
        year: "numeric"
    });
}
// ============================================================
// RECORRIDO GPS: inicio, fin y posiciones intermedias
// ============================================================
// Escala temporal: violeta = más antiguo; amarillo = más reciente.
// Colores inspirados en la paleta Plasma. No dependen de las actividades.
const ESCALA_COLORES_TRAYECTO = [
    [13, 8, 135], [126, 3, 168], [204, 71, 120],
    [248, 149, 64], [240, 249, 33]
];
const COLOR_SIN_HORA_GPS = "#94a3b8";
let minHoraRealTrayecto = NaN;
let maxHoraRealTrayecto = NaN;
function milisegundosGPS(r) {
    if (!r || !r.fecha_gps) return NaN;
    const ms = Date.parse(r.fecha_gps);
    return Number.isFinite(ms) ? ms : NaN;
}
function colorGradienteTiempo(fraccion) {
    const f = Math.max(0, Math.min(1, fraccion));
    const u = f * (ESCALA_COLORES_TRAYECTO.length - 1);
    const i = Math.min(ESCALA_COLORES_TRAYECTO.length - 2, Math.floor(u));
    const t = u - i;
    const c0 = ESCALA_COLORES_TRAYECTO[i];
    const c1 = ESCALA_COLORES_TRAYECTO[i + 1];
    const rgb = c0.map((c, j) => Math.round(c + (c1[j] - c) * t));
    return "#" + rgb.map(c => c.toString(16).padStart(2, "0")).join("");
}
function colorHoraGPS(ms) {
    if (!Number.isFinite(ms)) return COLOR_SIN_HORA_GPS;
    if (!Number.isFinite(minHoraRealTrayecto) || !Number.isFinite(maxHoraRealTrayecto))
        return COLOR_SIN_HORA_GPS;
    if (minHoraRealTrayecto === maxHoraRealTrayecto) return colorGradienteTiempo(0.5);
    return colorGradienteTiempo((ms - minHoraRealTrayecto) /
        (maxHoraRealTrayecto - minHoraRealTrayecto));
}
function colorRegistroTrayecto(registro) {
    return colorHoraGPS(milisegundosGPS(registro));
}
function actualizarEscalaTiempoTrayecto() {
    const tiempos = registrosEnTrayecto.map(milisegundosGPS).filter(Number.isFinite);
    const escala = document.getElementById("escalaTiempoTrayecto");
    const hayRango = tiempos.length > 1 && Math.min(...tiempos) < Math.max(...tiempos);
    escala.style.display = hayRango ? "block" : "none";
    if (!hayRango) return;
    const distintasFechas = diaRegistroGPS(new Date(minHoraRealTrayecto).toISOString()) !==
        diaRegistroGPS(new Date(maxHoraRealTrayecto).toISOString());
    const etiquetaHora = (ms) => {
        const valor = new Date(ms).toISOString();
        const hora = fechaRegistroGPS(valor);
        return distintasFechas ? diaRegistroGPS(valor).slice(0, 5) + " " + hora : hora;
    };
    [100, 75, 50, 25, 0].forEach(p => {
        const instante = minHoraRealTrayecto +
            (maxHoraRealTrayecto - minHoraRealTrayecto) * p / 100;
        document.getElementById("horaTrayecto" + p).textContent = etiquetaHora(instante);
    });
    document.getElementById("avisoHoraFaltanteTrayecto").style.display =
        tiempos.length < registrosEnTrayecto.length ? "block" : "none";
}
function fechaHoraRealGPS(valor) {
    if (!valor) return "--";
    const fecha = new Date(valor);
    if (Number.isNaN(fecha.getTime())) return "--";
    return diaRegistroGPS(valor) + " · " + fecha.toLocaleTimeString("es-AR", {
        timeZone: "America/Argentina/Buenos_Aires",
        hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23"
    });
}
function contenidoPopupTrayecto(r) {
    const lat = Number(r.field2);
    const lon = Number(r.field3);
    const id = r.prueba_id != null && /^[0-9]+$/.test(String(r.prueba_id))
        ? String(r.prueba_id) : "--";
    return '<div class="pip-popup-gps" style="color:#172334;background:#ffffff">'
        + '<div><b>Prueba:</b> ' + id + '</div>'
        + '<div><b>Inicio de prueba:</b> ' + fechaHoraRealGPS(r.fecha_inicio_adquisicion) + '</div>'
        + '<div><b>Fecha y hora GPS:</b> ' + fechaHoraRealGPS(r.fecha_gps) + '</div>'
        + '<div><b>Lat:</b> ' + lat.toFixed(7) + '</div>'
        + '<div><b>Lon:</b> ' + lon.toFixed(7) + '</div>'
        + '</div>';
}
function crearMarcadorTrayecto(indice, ubicacion) {
    const registro = registrosEnTrayecto[indice];
    const esInicio = indice === 0;
    const esFin = indice === registrosEnTrayecto.length - 1;
    const popup = contenidoPopupTrayecto(registro);
    // I/F indican los extremos; el color siempre corresponde a la hora GPS.
    if (esInicio || esFin) {
        const color = colorRegistroTrayecto(registro);
        const letra = esInicio && esFin ? "I/F" : (esInicio ? "I" : "F");
        const descripcion = esInicio && esFin ? "Inicio y fin" : (esInicio ? "Inicio" : "Fin");
        const html = '<div style="width:32px;height:32px;display:flex;'
            + 'align-items:center;justify-content:center;'
            + 'border:2px solid white;border-radius:50%;'
            + 'background:' + color + ';color:white;font-weight:bold;'
            + 'font-size:' + (letra === "I/F" ? "14" : "15") + 'px;'
            + 'box-shadow:0 1px 5px #0008">' + letra + '</div>';
        return L.marker(ubicacion, {
            icon: L.divIcon({className: "", html, iconSize: [32, 32], iconAnchor: [16, 16]})
        }).bindPopup(popup).bindTooltip(descripcion).addTo(capaMarcadoresTrayecto);
    }
    return L.circleMarker(ubicacion, {
        radius: 7, color: "#ffffff", weight: 2,
        fillColor: colorRegistroTrayecto(registro), fillOpacity: 1
    }).bindPopup(popup).addTo(capaMarcadoresTrayecto);
}
function dibujarMarcadoresTrayecto() {
    if (!capaMarcadoresTrayecto) return;
    capaMarcadoresTrayecto.clearLayers();
    for (const i of indicesMarcadoresGPS(registrosEnTrayecto)) {
        const r = registrosEnTrayecto[i];
        crearMarcadorTrayecto(i, [Number(r.field2), Number(r.field3)]);
    }
}
function dibujarFlechasTrayecto() {
    if (!capaFlechasTrayecto) return;
    capaFlechasTrayecto.clearLayers();
    const datos = indicesMarcadoresGPS(registrosEnTrayecto).map(i => registrosEnTrayecto[i]);
    for (let i = 1; i < datos.length; i++) {
        const a = mapaTrayecto.latLngToLayerPoint([Number(datos[i - 1].field2), Number(datos[i - 1].field3)]);
        const b = mapaTrayecto.latLngToLayerPoint([Number(datos[i].field2), Number(datos[i].field3)]);
        const dx = b.x - a.x, dy = b.y - a.y;
        const posiciones = fraccionesFlechasTrayecto(Math.hypot(dx, dy));
        if (!posiciones.length) continue;
        const angulo = Math.atan2(dy, dx) * 180 / Math.PI;
        const html = '<svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true" '
            + 'style="display:block;transform:rotate(' + angulo + 'deg);pointer-events:none">'
            + '<path d="M4 3 L10 7 L4 11" fill="none" stroke="#152338" stroke-width="3.6" stroke-linecap="round" stroke-linejoin="round"/>'
            + '<path d="M4 3 L10 7 L4 11" fill="none" stroke="#ffffff" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>'
            + '</svg>';
        for (const f of posiciones) {
            const punto = mapaTrayecto.layerPointToLatLng(L.point(a.x + dx * f, a.y + dy * f));
            L.marker(punto, {icon: L.divIcon({className: '', html,
                iconSize: [14, 14], iconAnchor: [7, 7]}),
                interactive: false, keyboard: false, zIndexOffset: -1000
            }).addTo(capaFlechasTrayecto);
        }
    }
}
function dibujarTrayectoGPS(gps) {
    capaLineasTrayecto.clearLayers();
    registrosEnTrayecto = gps.slice();
    document.getElementById("sinDatosTrayecto").style.display =
        gps.length ? "none" : "block";
    // La escala de color usa exclusivamente horas reales adquiridas por GPS.
    // No usa la hora de recepción en Render para asignar los colores.
    const tiemposValidos = registrosEnTrayecto.map(milisegundosGPS).filter(Number.isFinite);
    minHoraRealTrayecto = tiemposValidos.length ? Math.min(...tiemposValidos) : NaN;
    maxHoraRealTrayecto = tiemposValidos.length ? Math.max(...tiemposValidos) : NaN;
    actualizarEscalaTiempoTrayecto();
    const registrosVisibles = indicesMarcadoresGPS(registrosEnTrayecto)
        .map(i => registrosEnTrayecto[i]);
    for (let i = 1; i < registrosVisibles.length; i++) {
        const anterior = registrosVisibles[i - 1];
        const actual = registrosVisibles[i];
        const real0 = milisegundosGPS(anterior);
        const real1 = milisegundosGPS(actual);
        // Unir exclusivamente los marcadores retenidos; conservar el estilo temporal.
        const consecutivos = intervaloGPSAdmisible(anterior, actual) &&
            Number.isInteger(Number(anterior.bloque)) &&
            Number(actual.bloque) === Number(anterior.bloque) + 1;
        const origen = [Number(anterior.field2), Number(anterior.field3)];
        const destino = [Number(actual.field2), Number(actual.field3)];
        const horasReales = Number.isFinite(real0) && Number.isFinite(real1);
        // Fragmentos pequeños generan una transición suave de violeta a amarillo
        // en función del tiempo entre mediciones (interpolación visual lineal).
        // Si faltan horas GNSS, el segmento queda gris y discontinuo.
        const partes = horasReales ? 16 : 1;
        for (let j = 0; j < partes; j++) {
            const a = j / partes;
            const b = (j + 1) / partes;
            const interp = f => [
                origen[0] + (destino[0] - origen[0]) * f,
                origen[1] + (destino[1] - origen[1]) * f
            ];
            const medio = (a + b) / 2;
            const ms = horasReales ? real0 + (real1 - real0) * medio : NaN;
            const tramo = L.polyline([interp(a), interp(b)], {
                color: colorHoraGPS(ms), weight: 5, opacity: 0.96,
                dashArray: (consecutivos && horasReales) ? null : "6,9"
            });
            tramo.bindTooltip(consecutivos && horasReales
                ? "Trayecto entre mediciones GPS"
                : "Unión orientativa entre mediciones GPS");
            tramo.addTo(capaLineasTrayecto);
        }
    }
    dibujarMarcadoresTrayecto();
    dibujarFlechasTrayecto();
    if (!rutaCentrada && registrosEnTrayecto.length) {
        const limites = L.latLngBounds(registrosEnTrayecto.map(r => [
            Number(r.field2), Number(r.field3)
        ]));
        mapaTrayecto.fitBounds(limites.pad(0.2), {maxZoom: 16});
        rutaCentrada = true;
    }
}
// ============================================================
// PROCESAMIENTO GENERAL
// ============================================================
function procesar() {
    const actividades = registros.filter(
        r => (
            r.field1 !== null
            && [0, 1, 2, 3, 4, 5].includes(
                Number(r.field1)
            )
        )
    );
    const conteos = [0, 0, 0, 0, 0, 0];
    actividades.forEach(registro => {
        const clase = Number(
            registro.field1
        );
        conteos[clase]++;
    });
    const total = actividades.length;
    grafico.data.datasets[0].data = (
        conteos.map(
            n => total
                ? n * 100 / total
                : 0
        )
    );
    grafico.update();
    conteos.forEach((n, i) => {
        const porcentaje = total ? n * 100 / total : 0;
        const textoPorcentaje = porcentaje.toLocaleString("es-AR", {
            minimumFractionDigits: 1, maximumFractionDigits: 1
        });
        document.getElementById("c" + i).textContent =
            n + " (" + textoPorcentaje + " %)";
    });
    // --------------------------------------------------------
    // ULTIMO COMPORTAMIENTO
    // --------------------------------------------------------
    const ultimo = registros[
        registros.length - 1
    ];
    document.getElementById(
        "fecha"
    ).textContent = ultimo
        ? new Date(
            ultimo.created_at
        ).toLocaleString("es-AR")
        : "--";
    const ultimaActividad = [
        ...registros
    ].reverse().find(
        r => (
            r.field1 !== null
            && [0, 1, 2, 3, 4, 5].includes(
                Number(r.field1)
            )
        )
    );
    document.getElementById(
        "comportamiento"
    ).textContent = ultimaActividad
        ? nombres[
            Number(ultimaActividad.field1)
        ]
        : "--";
    // --------------------------------------------------------
    // POSICIONES GPS
    // --------------------------------------------------------
    // El orden del recorrido usa la hora GNSS cuando está disponible.
    // En datos antiguos mantiene la referencia temporal registrada en Supabase.
    const registrosGPS = registros.filter(gpsValido).sort((a, b) => {
        const instanteA = Date.parse(a.fecha_gps || a.created_at) || 0;
        const instanteB = Date.parse(b.fecha_gps || b.created_at) || 0;
        return instanteA - instanteB;
    });
    // --------------------------------------------------------
    // PUNTOS GPS INTERACTIVOS + ULTIMA UBICACION
    // --------------------------------------------------------
    const ultimoGPS = registrosGPS.length
        ? registrosGPS[registrosGPS.length - 1]
        : null;
    if (ultimoGPS) {
        const posicion = [
            Number(ultimoGPS.field2),
            Number(ultimoGPS.field3)
        ];
        document.getElementById("latitud").textContent = posicion[0];
        document.getElementById("longitud").textContent = posicion[1];
        document.getElementById("fechaGPS").textContent = fechaHoraRealGPS(ultimoGPS.fecha_gps);
        document.getElementById("fechaInicioPruebaGPS").textContent =
            fechaHoraRealGPS(ultimoGPS.fecha_inicio_adquisicion);
    } else {
        document.getElementById("latitud").textContent = "--";
        document.getElementById("longitud").textContent = "--";
        document.getElementById("fechaGPS").textContent = "--";
        document.getElementById("fechaInicioPruebaGPS").textContent = "--";
    }
    // Recorrido GPS con gradiente temporal de las horas GNSS.
    dibujarTrayectoGPS(registrosGPS);
    if (fuenteTrayecto === 'google') dibujarGoogleTrayecto();
    // Actualiza también los indicadores de la prueba seleccionada.
    procesarAnalisisPrueba();
}
// ============================================================
// ANALISIS DEL PERIODO: TIEMPO IMU, DESPLAZAMIENTO Y TRANSICIONES
// ============================================================
// El firmware PIP actual adquiere 300 muestras a 100 Hz por ventana:
// 3 segundos NOMINALES de actividad clasificada, sin incluir deep sleep.
// Los datos antiguos con ventanas de duración no acreditada no se
// convierten automáticamente a segundos.
const SEGUNDOS_VENTANA_PIP_ACTUAL = 300 / 100;
function formatoDuracionAnalisis(segundos) {
    const total = Math.round(segundos);
    const m = Math.floor(total / 60);
    const s = total % 60;
    if (m === 0) return s + ' s';
    return m + ' min ' + String(s).padStart(2, '0') + ' s';
}
function formatoDistanciaAnalisis(metros) {
    if (metros >= 1000) return (metros / 1000).toFixed(2) + ' km';
    return metros.toFixed(1) + ' m';
}
function pruebasParaAnalisis() {
    const pruebas = new Map();
    for (const registro of registros) {
        if (registro.prueba_id == null) continue;
        const id = String(registro.prueba_id);
        if (!pruebas.has(id)) {
            pruebas.set(id, {id, ventanas: [], gps: [], ultimoRegistro: ''});
        }
        const grupo = pruebas.get(id);
        if (registro.created_at && registro.created_at > grupo.ultimoRegistro) {
            grupo.ultimoRegistro = registro.created_at;
        }
        const clase = registro.field1;
        const n = Number(registro.numero_ventana);
        if (clase != null && Number.isInteger(Number(clase)) &&
            Number(clase) >= 0 && Number(clase) < nombres.length &&
            Number.isInteger(n) && n >= 1) {
            grupo.ventanas.push(registro);
        }
        if (gpsValido(registro)) grupo.gps.push(registro);
    }
    return [...pruebas.values()].sort((a, b) =>
        b.ultimoRegistro.localeCompare(a.ultimoRegistro) ||
        Number(b.id) - Number(a.id));
}
function distanciaAcumuladaGPS(gps) {
    const ordenados = gps.filter(gpsValido).map(r => ({
        registro: r,
        instante: Date.parse(r.fecha_gps || r.created_at)
    })).filter(p => Number.isFinite(p.instante)).sort((a, b) =>
        a.instante - b.instante ||
        Number(a.registro.bloque || 0) - Number(b.registro.bloque || 0));
    let metros = 0;
    for (let i = 1; i < ordenados.length; i++) {
        const anterior = ordenados[i - 1], actual = ordenados[i];
        if (actual.instante - anterior.instante > 45 * 60 * 1000) continue;
        metros += distancia(
            [Number(anterior.registro.field2), Number(anterior.registro.field3)],
            [Number(actual.registro.field2), Number(actual.registro.field3)]);
    }
    return metros;
}
function procesarAnalisisPrueba() {
    // El filtro general (última hora, 24 horas o histórico) ya se
    // aplica al conjunto de registros. No hay selector adicional.
    const pruebas = pruebasParaAnalisis();
    const totalTiempo = document.getElementById('tiempoTotalAnalisis');
    const barras = document.getElementById('barrasTiempoAnalisis');
    const distanciaEstimada = document.getElementById('distanciaGpsEstimadaAnalisis');
    const totalTransiciones = document.getElementById('totalTransicionesAnalisis');
    const transiciones = document.getElementById('listaTransicionesAnalisis');
    barras.replaceChildren();
    transiciones.replaceChildren();
    if (!pruebas.length) {
        totalTiempo.textContent = '--';
        distanciaEstimada.textContent = '--';
        totalTransiciones.textContent = '--';
        return;
    }
    const gps = pruebas.flatMap(p => p.gps);
    const ventanasPorPrueba = pruebas.map(p => ({
        ...p,
        ventanasOrdenadas: [...p.ventanas].sort((a, b) =>
            Number(a.numero_ventana) - Number(b.numero_ventana))
    }));
    // Solo el protocolo de 150 ventanas tiene duración nominal verificada.
    const conteos = Array(nombres.length).fill(0);
    let ventanasConTiempo = 0;
    for (const p of ventanasPorPrueba) {
        const maxNumero = Math.max(0, ...p.ventanasOrdenadas.map(v => Math.max(Number(v.numero_ventana), Number(v.prueba_max_ventana || 0))));
        const compatibles = maxNumero >= 75;
        for (const v of p.ventanasOrdenadas) {
            if (!compatibles) continue;
            conteos[Number(v.field1)]++;
            ventanasConTiempo++;
        }
    }
    if (!ventanasConTiempo) {
        totalTiempo.textContent = '--';
    } else {
        totalTiempo.textContent = formatoDuracionAnalisis(
            ventanasConTiempo * SEGUNDOS_VENTANA_PIP_ACTUAL);
        for (let i = 0; i < nombres.length; i++) {
            const porcentaje = 100 * conteos[i] / ventanasConTiempo;
            const fila = document.createElement('div');
            fila.className = 'analisis-fila-actividad';
            const etiqueta = document.createElement('div');
            etiqueta.className = 'analisis-fila-etiqueta';
            const nombre = document.createElement('span');
            nombre.textContent = nombres[i];
            const cantidad = document.createElement('span');
            cantidad.textContent = formatoDuracionAnalisis(
                conteos[i] * SEGUNDOS_VENTANA_PIP_ACTUAL) +
                ' · ' + porcentaje.toFixed(1) + '%';
            etiqueta.append(nombre, cantidad);
            const fondo = document.createElement('div');
            fondo.className = 'analisis-barra-fondo';
            const relleno = document.createElement('div');
            relleno.className = 'analisis-barra-relleno';
            relleno.style.background = colores[i];
            relleno.style.width = porcentaje + '%';
            fondo.appendChild(relleno);
            fila.append(etiqueta, fondo);
            barras.appendChild(fila);
        }
    }
    // Distancia acumulada con TODOS los GPS válidos del periodo, incluidos
    // los que el mapa oculta por proximidad. Se unen también pruebas distintas.
    // Se conserva el límite temporal de 45 minutos para evitar grandes huecos.
    const metrosEstimados = distanciaAcumuladaGPS(gps);
    distanciaEstimada.textContent = metrosEstimados > 0
        ? formatoDistanciaAnalisis(metrosEstimados)
        : '--';
    // Contar por prueba y bloque: nunca atravesar pausas de 50 a 51 o 100 a 101.
    const conteosTransiciones = new Map();
    let cantidadCambios = 0;
    for (const p of ventanasPorPrueba) {
        const ventanas = p.ventanasOrdenadas;
        for (let i = 1; i < ventanas.length; i++) {
            const antes = ventanas[i - 1], despues = ventanas[i];
            const anterior = Number(antes.numero_ventana);
            const actual = Number(despues.numero_ventana);
            if (actual !== anterior + 1 ||
                Math.floor((anterior - 1) / 50) !== Math.floor((actual - 1) / 50)) continue;
            const a = Number(antes.field1), b = Number(despues.field1);
            if (a === b) continue;
            cantidadCambios++;
            const clave = a + ':' + b;
            conteosTransiciones.set(clave, (conteosTransiciones.get(clave) || 0) + 1);
        }
    }
    totalTransiciones.textContent = String(cantidadCambios);
    const ordenadas = [...conteosTransiciones.entries()].sort((a, b) => b[1] - a[1]);
    if (!ordenadas.length) {
        // El indicador numérico ya muestra cero.
    } else {
        for (const [clave, cantidad] of ordenadas.slice(0, 8)) {
            const [a, b] = clave.split(':').map(Number);
            const fila = document.createElement('div');
            fila.className = 'analisis-transicion';
            const nombre = document.createElement('span');
            nombre.textContent = nombres[a] + ' → ' + nombres[b];
            const veces = document.createElement('strong');
            const porcentaje = (100 * cantidad / cantidadCambios).toLocaleString("es-AR", {
                minimumFractionDigits: 1, maximumFractionDigits: 1
            });
            veces.textContent = cantidad + " (" + porcentaje + " %)";
            fila.append(nombre, veces);
            transiciones.appendChild(fila);
        }
    }
}
// ============================================================
// CARGAR PRUEBAS
// ============================================================
async function cargarPruebas(revision = revisionActualizacion) {
    // El archivo diario no depende del período elegido para mapas y gráficos.
    const url = "/api/pruebas/dias?periodo=todos";
    const respuesta = await fetch(url, {cache: "no-store"});
    const datos = await respuesta.json();
    if (revision !== revisionActualizacion) return;
    if (!respuesta.ok) throw new Error(datos.error || "Error");
    const tabla = document.getElementById("tablaPruebas");
    tabla.replaceChildren();
    (datos.dias || []).forEach(dia => {
        const tr = document.createElement("tr");
        [dia.fecha_local, dia.cantidad_pruebas, dia.cantidad,
            dia.comportamiento].forEach(valor => {
            const td = document.createElement("td");
            td.textContent = String(valor);
            tr.appendChild(td);
        });
        const td = document.createElement("td");
        const enlace = document.createElement("a");
        enlace.className = "descarga-dia";
        enlace.href = "/api/pruebas/dia.csv?fecha=" + encodeURIComponent(dia.fecha);
        enlace.textContent = "Descargar CSV del día";
        td.appendChild(enlace);
        tr.appendChild(td);
        tabla.appendChild(tr);
    });
    if (!(datos.dias || []).length) {
        const tr = document.createElement("tr");
        const td = document.createElement("td");
        td.colSpan = 5;
        td.textContent = "Sin pruebas registradas.";
        tr.appendChild(td);
        tabla.appendChild(tr);
    }
}
// ============================================================
// ACTUALIZACION GENERAL
// ============================================================
let revisionActualizacion = 0;
let primeraCargaPublica = true;
async function actualizar() {
    const revision = ++revisionActualizacion;
    const estado = document.getElementById(
        "estado"
    );
    // Consultar el archivo de descargas aunque falle el filtro del panel.
    const estadoDescargas = document.getElementById("estadoDescargasDiarias");
    const cargaDescargas = cargarPruebas(revision).then(() => {
        if (revision !== revisionActualizacion) return;
        estadoDescargas.hidden = true;
    }).catch(error => {
        if (revision !== revisionActualizacion) return;
        estadoDescargas.textContent = "No se pudo actualizar el listado de descargas: " + error.message;
        estadoDescargas.hidden = false;
    });
    let params;
    try {
        params = parametrosPeriodoPublico();
    } catch (error) {
        estado.textContent = error.message;
        return;
    }
    const periodo = params.get("periodo");
    estado.textContent = "Actualizando...";
    try {
        const url = "/api/datos?" + params.toString();
        const respuesta = await fetch(
            url,
            {
                cache: "no-store"
            }
        );
        let datos = await respuesta.json();
        if (revision !== revisionActualizacion) return;
        if (!respuesta.ok) {
            throw new Error(
                datos.error || "Error"
            );
        }

        // Solo al iniciar la web: si las últimas 24 h están vacías,
        // seleccionar Histórico con la fecha del DÍA COMPLETO más reciente.
        // Los cambios de período realizados por el usuario no activan esto.
        if (primeraCargaPublica && periodo === '24h' &&
            (!Array.isArray(datos.feeds) || datos.feeds.length === 0)) {
            try {
                const respuestaDia = await fetch('/api/datos?periodo=ultima', {
                    cache: 'no-store'
                });
                if (revision !== revisionActualizacion) return;
                if (respuestaDia.ok) {
                    const diaReciente = await respuestaDia.json();
                    if (revision !== revisionActualizacion) return;
                    if (Array.isArray(diaReciente.feeds) && diaReciente.feeds.length &&
                        /^[0-9]{4}-[0-9]{2}-[0-9]{2}$/.test(diaReciente.dia_consultado || '')) {
                        document.getElementById('periodo').value = 'personalizado';
                        document.getElementById('fechaHistorica').value = diaReciente.dia_consultado;
                        document.getElementById('horaDesde').value = '00:00';
                        document.getElementById('horaHasta').value = '00:00';
                        mostrarControlesHistorico();
                        datos = diaReciente;
                    }
                }
            } catch (error) {
                // Si no se puede consultar el último día, mantener las
                // últimas 24 horas sin bloquear el resto de la página.
                console.warn('No se pudo recuperar el último día con pruebas:', error);
            }
        }
        primeraCargaPublica = false;

        registros = (
            datos.feeds || []
        ).filter(
            r => r.created_at
        ).sort(
            (a, b) => (
                new Date(a.created_at)
                - new Date(b.created_at)
            )
        );
        procesar();
        await cargaDescargas;
        if (revision !== revisionActualizacion) return;
        estado.textContent = 'Actualizado';
    } catch (error) {
        if (revision !== revisionActualizacion) return;
        estado.textContent = "Error: " + error.message;
    }
}
// ============================================================
// FECHA LOCAL
// ============================================================
function fechaLocalHoy() {
    const ahora = new Date();
    const anio = ahora.getFullYear();
    const mes = String(
        ahora.getMonth() + 1
    ).padStart(2, "0");
    const dia = String(
        ahora.getDate()
    ).padStart(2, "0");
    return (
        anio
        + "-"
        + mes
        + "-"
        + dia
    );
}
// ============================================================
// INICIALIZACION
// ============================================================
const partesHoyPublico = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'America/Argentina/Buenos_Aires', year: 'numeric', month: '2-digit', day: '2-digit'
}).formatToParts(new Date());
const parteHoyPublico = tipo => partesHoyPublico.find(p => p.type === tipo).value;
const hoy = parteHoyPublico('year') + '-' + parteHoyPublico('month') + '-' + parteHoyPublico('day');
document.getElementById(
    "fechaHistorica"
).value = hoy;
actualizar();
setInterval(
    actualizar,
    30000
);
</script>
</body>
</html>
"""


# ============================================================
# PAGINA PRINCIPAL
# ============================================================

@app.route("/")
def inicio():

    return render_template_string(
        HTML,
        css=CSS,
        logo_unco=LOGO_UNCO,
        logo_boca=LOGO_BOCA,
        mapbox_public_token=MAPBOX_PUBLIC_TOKEN,
        google_maps_api_key=GOOGLE_MAPS_API_KEY
    )


# ============================================================
# DRAGINO OLG02 - PROTOCOLO BINARIO PIP V1
# ============================================================
# El Dragino reenvia {"hex": "..."} con X-Import-Token.
# La tabla SQL persiste los paquetes DATA hasta recibir END.
# No se emite SAVED por HTTP hasta confirmar Supabase.


def _preparar_dragino():
    with engine.begin() as con:
        con.execute(text("""
            CREATE TABLE IF NOT EXISTS dragino_pip_paquetes (
                collar_id VARCHAR(80) NOT NULL,
                test_id BIGINT NOT NULL,
                indice INTEGER NOT NULL,
                total INTEGER NOT NULL,
                tipo INTEGER NOT NULL,
                hexdata TEXT NOT NULL,
                PRIMARY KEY (collar_id, test_id, indice)
            )
        """))


_preparar_dragino()


def _validar_paquete_dragino(hexadecimal):
    if not isinstance(hexadecimal, str):
        raise ValueError('Cada paquete debe ser una cadena hexadecimal')
    hexadecimal = hexadecimal.strip().lower()
    if not hexadecimal or len(hexadecimal) > 510:
        raise ValueError('Hex invalido')
    try:
        b = bytes.fromhex(hexadecimal)
    except ValueError:
        raise ValueError('Hex invalido')
    if not 12 <= len(b) <= 255:
        raise ValueError('Longitud LoRa invalida')
    magic, version, tipo, test_id, indice, total = struct.unpack_from('<2sBBIHH', b)
    if magic != b'PC' or version != 1 or test_id == 0:
        raise ValueError('Cabecera PIP V1 invalida')
    if tipo not in (2, 3, 4, 6):
        raise ValueError('No es un paquete de datos GPS/IMU/END')
    if not 1 <= total <= 51:
        raise ValueError('Total de paquetes invalido')
    if tipo == 6:
        # END normal: 14 B. END convertido: 15 B, modo efectivo=1,
        # ultimo byte=2 (modo original Investigador; motivo: memoria).
        if len(b) not in (14, 15) or b[12] not in (1, 2) or b[13] not in (0, 1):
            raise ValueError('END invalido')
        if len(b) == 15 and (b[12] != 1 or b[14] != 2):
            raise ValueError('END de degradacion invalido')
        if not 1 <= indice <= 150 or (b[13] == 0 and indice != 150) or (b[13] == 1 and indice < MIN_VENTANAS_RECUPERACION):
            raise ValueError('Cantidad de ventanas END invalida')
        if total != (1 if b[12] == 1 else 1 + (indice + 2) // 3):
            raise ValueError('Total de paquetes END no coincide con modo y ventanas')
        indice_db = -1
    else:
        if indice >= total or len(b) < 13:
            raise ValueError('DATA invalido')
        if (indice == 0 and tipo not in (2, 3)) or (indice > 0 and tipo != 4):
            raise ValueError('Tipo de DATA incompatible con indice')
        indice_db = indice
    return dict(test_id=test_id, indice=indice_db, total=total,
                tipo=tipo, hexdata=hexadecimal)


_lock_dragino_local = RLock()


@contextmanager
def _serializar_prueba_dragino(test_id):
    """Evita carreras entre un END normal y la conversion de la misma prueba.
    Postgres: bloqueo entre procesos; SQLite: desarrollo local de un proceso.
    """
    if engine.dialect.name == 'postgresql':
        with engine.begin() as con:
            con.execute(text('SELECT pg_advisory_xact_lock(:clave)'),
                        {'clave': (0x504950 << 32) | test_id})
            yield
    else:
        with _lock_dragino_local:
            yield


def _end_degradado(paquete):
    return paquete['tipo'] == 6 and len(bytes.fromhex(paquete['hexdata'])) == 15


def _validar_conversion_dragino(collar_id, paquetes):
    """Exige DATA_USUARIO + END extendido en el MISMO lote HTTP.
    Valida todos los datos antes de reemplazar cualquier recepcion parcial.
    """
    if len(paquetes) != 2 or sorted(p['indice'] for p in paquetes) != [-1, 0]:
        raise ValueError('Conversion requiere DATA y END juntos')
    fin = next(p for p in paquetes if p['indice'] == -1)
    data = next(p for p in paquetes if p['indice'] == 0)
    if not _end_degradado(fin) or data['tipo'] != 2 or data['total'] != 1 or fin['total'] != 1:
        raise ValueError('Lote de conversion invalido')
    b = bytes.fromhex(fin['hexdata'])
    cantidad = struct.unpack_from('<H', b, 8)[0]
    _decodificar_paquetes_pip(dict(collar_id=collar_id, test_id=fin['test_id'],
                                  mode=1, incomplete=bool(b[13]), window_count=cantidad,
                                  packet_count=1, packets=[data['hexdata']]))


def _guardar_lote_dragino(collar_id, paquetes, convertir=False):
    # Una sola transaccion SQL para todos los paquetes del lote.
    # Los duplicados identicos son seguros; los distintos se rechazan.
    with engine.begin() as con:
        clave = {'collar_id': collar_id, 'test_id': paquetes[0]['test_id']}
        filas = con.execute(text("""
            SELECT indice,total,tipo,hexdata FROM dragino_pip_paquetes
            WHERE collar_id=:collar_id AND test_id=:test_id
        """), clave).mappings().all()
        convertido = any(_end_degradado(f) for f in filas)
        if convertido and not convertir:
            raise ValueError('Prueba ya convertida; reenviar DATA y END de conversion juntos')
        if convertir and not convertido and filas:
            if any(f['total'] == 1 or f['tipo'] == 2 for f in filas):
                raise ValueError('Conversion incompatible con prueba Usuario previa')
            # Solo se reemplaza una recepcion Investigador no finalizada.
            # DELETE + INSERT quedan en una transaccion; no se tocan las
            # pruebas ni las caracteristicas ya confirmadas en Supabase.
            con.execute(text("""
                DELETE FROM dragino_pip_paquetes
                WHERE collar_id=:collar_id AND test_id=:test_id
            """), clave)
        for paquete in paquetes:
            parametros = dict(collar_id=collar_id, **paquete)
            con.execute(text("""
                INSERT INTO dragino_pip_paquetes
                (collar_id,test_id,indice,total,tipo,hexdata)
                VALUES (:collar_id,:test_id,:indice,:total,:tipo,:hexdata)
                ON CONFLICT (collar_id,test_id,indice) DO NOTHING
            """), parametros)
            previo = con.execute(text("""
                SELECT total,tipo,hexdata FROM dragino_pip_paquetes
                WHERE collar_id=:collar_id AND test_id=:test_id AND indice=:indice
            """), parametros).mappings().first()
            if (not previo or
                (previo['total'], previo['tipo'], previo['hexdata']) !=
                (paquete['total'], paquete['tipo'], paquete['hexdata'])):
                raise ValueError('Conflicto: paquete repetido con datos diferentes')


def _leer_paquetes_dragino(collar_id, test_id):
    with engine.connect() as con:
        filas = con.execute(text("""
            SELECT indice,total,tipo,hexdata FROM dragino_pip_paquetes
            WHERE collar_id=:collar_id AND test_id=:test_id
            ORDER BY indice
        """), {'collar_id': collar_id, 'test_id': test_id}).mappings().all()
    return [dict(f) for f in filas]


def _resultado_dragino(collar_id, test_id):
    filas = _leer_paquetes_dragino(collar_id, test_id)
    fin = next((f for f in filas if f['indice'] == -1), None)
    if fin is None:
        return jsonify({'received': True, 'test_id': test_id, 'saved': False,
                        'data_recibidos': len(filas), 'esperando': 'END'}), 201
    b = bytes.fromhex(fin['hexdata'])
    _, _, _, _, cantidad, total = struct.unpack_from('<2sBBIHH', b)
    modo, incompleta = b[12], bool(b[13])
    if total != fin['total'] or any(f['total'] != total for f in filas):
        raise ValueError('Cantidad total inconsistente')
    datos = {f['indice']: f['hexdata'] for f in filas if f['indice'] >= 0}
    faltantes = [i for i in range(total) if i not in datos]
    if faltantes:
        return jsonify({'received': True, 'test_id': test_id, 'saved': False,
                        'faltantes': faltantes}), 201
    resultado = dict(collar_id=collar_id, test_id=test_id, mode=modo,
                     window_count=cantidad, incomplete=incompleta,
                     packet_count=total, packets=[datos[i] for i in range(total)],
                     degradada_por_memoria=_end_degradado(fin))
    return _guardar_resultado_pip(resultado)


@app.route('/api/dragino/uplink', methods=['POST'])
def dragino_recibir_uplink():
    if not token_valido():
        return jsonify({'error': 'Token incorrecto'}), 403
    datos = request.get_json(silent=True)
    if not isinstance(datos, dict):
        return jsonify({'error': 'Se requiere un objeto JSON'}), 400
    if isinstance(datos.get('hex'), str) and 'packets' not in datos:
        hexadecimales = [datos['hex']]
    elif isinstance(datos.get('packets'), list) and 'hex' not in datos:
        hexadecimales = datos['packets']
        if not 1 <= len(hexadecimales) <= 52:
            return jsonify({'error': 'El lote debe contener entre 1 y 52 paquetes'}), 400
    else:
        return jsonify({'error': 'Se requiere hex o packets (no ambos)'}), 400
    try:
        collar_id = datos.get('collar_id', DISPOSITIVO)
        if collar_id == 'collar-01':
            collar_id = DISPOSITIVO
        if collar_id != DISPOSITIVO:
            raise ValueError('collar_id no registrado')
        paquetes = [_validar_paquete_dragino(h) for h in hexadecimales]
        test_ids = {p['test_id'] for p in paquetes}
        totales = {p['total'] for p in paquetes}
        if len(test_ids) != 1 or len(totales) != 1:
            raise ValueError('El lote debe pertenecer a una sola prueba y tener el mismo total')
        test_id = paquetes[0]['test_id']
        convertir = any(_end_degradado(p) for p in paquetes)
        with _serializar_prueba_dragino(test_id):
            if convertir:
                _validar_conversion_dragino(collar_id, paquetes)
                existentes = supabase_get('ingestas_lora', {
                    'select': 'prueba_id,estado', 'collar_id': f'eq.{collar_id}',
                    'test_id': f'eq.{test_id}', 'limit': 1
                })
                if existentes:
                    prueba_id = existentes[0]['prueba_id']
                    finalizada = existentes[0]['estado'] == 'finalizada'
                    if not finalizada:
                        # finalizar_prueba ocurre antes de confirmar ingestas_lora.
                        # Si fallo solo esa ultima confirmacion, no perder detalles.
                        padres = supabase_get('pruebas', {
                            'select': 'estado', 'id': f'eq.{prueba_id}', 'limit': 1
                        })
                        if not padres:
                            raise RuntimeError('Ingesta sin prueba padre')
                        finalizada = padres[0]['estado'] == 'finalizada'
                        if finalizada:
                            supabase_patch('ingestas_lora', {
                                'collar_id': f'eq.{collar_id}', 'test_id': f'eq.{test_id}'
                            }, {'estado': 'finalizada'})
                    if finalizada:
                        # Si se perdio SAVED, conservar el resultado original completo.
                        return jsonify({'saved': True, 'test_id': test_id,
                                        'prueba_id': prueba_id})
            _guardar_lote_dragino(collar_id, paquetes, convertir=convertir)
            app.logger.info('DRAGINO PIP lote test=%d paquetes=%d total=%d convertido=%s',
                            test_id, len(paquetes), paquetes[0]['total'], convertir)
            return _resultado_dragino(collar_id, test_id)
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    except (requests.RequestException, RuntimeError):
        app.logger.exception('Error guardando prueba Dragino en Supabase')
        return jsonify({'error': 'Error de almacenamiento'}), 502
    except Exception:
        app.logger.exception('Error procesando lote Dragino')
        return jsonify({'error': 'Error interno procesando paquetes'}), 502


# El Dragino puede consultar las ordenes existentes usando el mismo token
# que utiliza para el uplink. No se confirma ninguna orden al consultarla.
@app.route('/api/dragino/command',methods=['GET'])
def dragino_consultar_orden():
    if not token_valido():
        return jsonify({'error':'Token incorrecto'}),403
    try:
        dispositivo=consultar_dispositivo()
        if not dispositivo:
            return jsonify({'error':'Dispositivo no encontrado'}),404
        comandos=supabase_get('comandos',{
            'select':'id,tipo,valor',
            'dispositivo_id':f"eq.{dispositivo['id']}",
            'estado':'eq.pendiente','order':'id.asc','limit':100})
        if not comandos:
            return jsonify({'revision':0,'action':'none'}),200
        elegido=(next((c for c in reversed(comandos) if c['tipo']=='cancelar'),None)
                 or next((c for c in reversed(comandos) if c['tipo']=='detener'),None)
                 or comandos[-1])
        tipo,valor=elegido['tipo'],elegido.get('valor')
        if tipo=='cancelar':
            accion,modo='cancel',None
        elif tipo=='detener':
            accion,modo='stop',None
        elif tipo in ('cambiar_modo','nueva_prueba'):
            if valor not in ('usuario','investigador'):
                valor=dispositivo.get('modo_actual') or 'usuario'
            accion,modo='start',1 if valor=='usuario' else 2
        else:
            return jsonify({'error':'Tipo de comando no compatible'}),409
        return jsonify({'revision':elegido['id'],'action':accion,'mode':modo}),200
    except (requests.RequestException,RuntimeError):
        app.logger.exception('Error consultando orden Dragino')
        return jsonify({'error':'Error consultando Supabase'}),502


# Se confirma solo tras recibir del collar la respuesta LoRa correspondiente.
@app.route('/api/dragino/command/ack',methods=['POST'])
def dragino_confirmar_orden():
    if not token_valido():
        return jsonify({'error':'Token incorrecto'}),403
    datos=request.get_json(silent=True)
    if (not isinstance(datos,dict) or type(datos.get('revision')) is not int
        or datos['revision']<=0 or datos.get('confirmed') is not True):
        return jsonify({'error':'Confirmacion invalida'}),400
    try:
        dispositivo=consultar_dispositivo()
        if not dispositivo:
            return jsonify({'error':'Dispositivo no encontrado'}),404
        ordenes=supabase_get('comandos',{
            'select':'id,tipo,valor,estado','id':f"eq.{datos['revision']}",
            'dispositivo_id':f"eq.{dispositivo['id']}",'limit':1})
        if not ordenes:
            return jsonify({'error':'Orden inexistente'}),404
        orden=ordenes[0]
        if orden['estado']=='confirmado':
            return jsonify({'estado':'OK','revision':datos['revision'],'repetida':True}),200
        if orden['estado']!='pendiente':
            return jsonify({'error':'Orden no pendiente'}),409
        ahora=fecha_utc()
        cambio=supabase_patch('comandos',{
            'id':f"eq.{datos['revision']}",'estado':'eq.pendiente',
            'dispositivo_id':f"eq.{dispositivo['id']}"},
            {'estado':'confirmado','fecha_confirmacion':ahora,'fecha_envio':ahora})
        if not cambio:
            return jsonify({'error':'La orden cambio de estado'}),409
        if orden['tipo'] in ('nueva_prueba','cambiar_modo') and orden.get('valor') in ('usuario','investigador'):
            supabase_patch('dispositivos',{'id':f"eq.{dispositivo['id']}"},
                           {'modo_actual':orden['valor'],'ultima_comunicacion':ahora})
        else:
            supabase_patch('dispositivos',{'id':f"eq.{dispositivo['id']}"},
                           {'ultima_comunicacion':ahora})
        return jsonify({'estado':'OK','revision':datos['revision']}),200
    except (requests.RequestException,RuntimeError):
        app.logger.exception('Error confirmando orden Dragino')
        return jsonify({'error':'Error confirmando orden'}),502


# ============================================================
# ESTADISTICAS LORA V1 - independientes del guardado de ventanas
# ============================================================
STATS_CAMPOS = ("data_confirmados", "reintentos_acks", "reintentos_end",
                "nacks", "reenvios_selectivos", "duracion_tx_ms")
STATS_COLUMNAS = ("collar_id", "test_id", "version", "mode", *STATS_CAMPOS,
                  "saved_tx", "reintentos_saved", "stats_hex")


def validar_estadisticas_lora(datos):
    if not isinstance(datos, dict):
        raise ValueError("JSON inválido")
    if datos.get("collar_id") not in ("collar-01", DISPOSITIVO):
        raise ValueError("Collar no registrado")
    raw = datos.get("stats_hex")
    if not isinstance(raw, str) or not re.fullmatch(r"[0-9a-fA-F]{56}", raw):
        raise ValueError("STATS hexadecimal inválido")
    magic, cab_ver, tipo, test_id, ix, total = struct.unpack_from("<2sBBIHH", bytes.fromhex(raw))
    ver, modo, *valores = struct.unpack_from("<BB5HI", bytes.fromhex(raw), 12)
    if (magic, cab_ver, tipo, ix, total, ver) != (b"PC", 1, 14, 0, 0, 1) or not test_id or modo not in (1, 2):
        raise ValueError("Cabecera STATS inválida")
    fila = dict(collar_id=DISPOSITIVO, test_id=test_id, version=ver, mode=modo,
                stats_hex=raw.lower(), **dict(zip(STATS_CAMPOS, valores)))
    for campo in ("test_id", "version", "mode", *STATS_CAMPOS):
        if type(datos.get(campo)) is not int or datos[campo] != fila[campo]:
            raise ValueError(f"{campo} no coincide con STATS")
    sent, retry = datos.get("saved_tx"), datos.get("reintentos_saved")
    if sent is None and retry is None:
        pass
    elif (type(sent) is not int or type(retry) is not int or
          not 1 <= sent <= 0xffffffff or retry != sent - 1):
        raise ValueError("Contadores SAVED inválidos")
    fila.update(saved_tx=sent, reintentos_saved=retry)
    return fila


@app.route("/api/dragino/stats", methods=["POST"])
def dragino_guardar_stats():
    if not token_valido():
        return jsonify({"error": "Token incorrecto"}), 403
    try:
        fila = validar_estadisticas_lora(request.get_json(silent=True))
        verificar_supabase()
        # Insertar sin sobrescribir: una retransmisión no altera la primera medición.
        r = requests.post(f"{SUPABASE_URL}/rest/v1/estadisticas_lora",
                          params={"on_conflict": "collar_id,test_id"},
                          headers={**headers_supabase(escritura=True),
                                   "Prefer": "resolution=ignore-duplicates,return=minimal"},
                          json=fila, timeout=10)
        r.raise_for_status()
        filas = supabase_get("estadisticas_lora", {
            "select": ",".join(STATS_COLUMNAS), "collar_id": f"eq.{DISPOSITIVO}",
            "test_id": f"eq.{fila['test_id']}", "limit": 1})
        if not filas:
            raise RuntimeError("No se confirmó STATS en Supabase")
        if any(filas[0].get(c) != fila[c] for c in STATS_COLUMNAS):
            return jsonify({"error": "STATS en conflicto", "test_id": fila["test_id"]}), 409
        return jsonify({"saved": True, "test_id": fila["test_id"]}), 200
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except (requests.RequestException, RuntimeError):
        app.logger.exception("Error almacenando estadísticas LoRa")
        return jsonify({"error": "No se confirmó STATS"}), 502


@app.route("/admin/api/estadisticas_lora", methods=["GET"])
def admin_estadisticas_lora():
    if not administrador_autenticado():
        return jsonify({"error": "No autorizado"}), 401
    try:
        exportar_csv = request.args.get("formato") == "csv"
        solo_resumen = not exportar_csv and request.args.get("resumen") == "1"
        limite_arg = "todas" if exportar_csv else request.args.get("limite", "50")
        if limite_arg not in ("20", "50", "100", "todas"):
            raise ValueError("Cantidad de pruebas inválida")
        limite = None if limite_arg == "todas" else int(limite_arg)
        periodo = request.args.get("periodo", "todos")
        modo = request.args.get("modo", "todos")
        if periodo not in ("todos", "hoy", "7", "30") or modo not in ("todos", "1", "2"):
            raise ValueError("Filtro inválido")
        hoy = datetime.now(ZONA).replace(hour=0, minute=0, second=0, microsecond=0)
        inicio = None if periodo == "todos" else hoy - timedelta(days=0 if periodo == "hoy" else int(periodo)-1)
        fin = hoy + timedelta(days=1)
        columnas = [c for c in STATS_COLUMNAS if c != "stats_hex"]
        # El ID LoRa no es cronológico. Recorrer STATS por cursor estable,
        # vincular la prueba real y filtrar/ordenar por fecha antes del límite.
        filas = []
        cursor = None
        while True:
            params = {"select": ",".join(columnas), "collar_id": f"eq.{DISPOSITIVO}",
                      "order": "test_id.asc", "limit": 100}
            if modo != "todos":
                params["mode"] = f"eq.{modo}"
            if cursor is not None:
                params["test_id"] = f"gt.{cursor}"
            lote = supabase_get("estadisticas_lora", params)
            if not lote:
                break
            if solo_resumen and inicio is None and limite is None:
                # Los indicadores no dependen de las fechas ni del orden.
                filas.extend(lote)
                siguiente = int(lote[-1]["test_id"])
                if cursor is not None and siguiente <= cursor:
                    raise RuntimeError("Cursor STATS inválido")
                cursor = siguiente
                if len(lote) < 100:
                    break
                continue
            ids = ",".join(str(int(r["test_id"])) for r in lote)
            ingestas = supabase_get("ingestas_lora", {
                "select": "test_id,prueba_id", "collar_id": f"eq.{DISPOSITIVO}",
                "test_id": f"in.({ids})"})
            vinculos = {int(r["test_id"]): int(r["prueba_id"]) for r in ingestas if r.get("prueba_id") is not None}
            pruebas = {}
            if vinculos:
                ids_pruebas = ",".join(str(i) for i in sorted(set(vinculos.values())))
                pruebas = {int(p["id"]): p for p in supabase_get("pruebas", {
                    "select": "id,fecha_inicio_adquisicion,fecha_fin", "id": f"in.({ids_pruebas})"})}
            for r in lote:
                p = pruebas.get(vinculos.get(int(r["test_id"])), {})
                fecha = interpretar_fecha(p.get("fecha_inicio_adquisicion")) or interpretar_fecha(p.get("fecha_fin"))
                if inicio is not None and (fecha is None or not inicio <= fecha < fin):
                    continue
                r["fecha_prueba"] = fecha.isoformat() if fecha is not None else None
                filas.append(r)
            siguiente = int(lote[-1]["test_id"])
            if cursor is not None and siguiente <= cursor:
                raise RuntimeError("Cursor STATS inválido")
            cursor = siguiente
            if len(lote) < 100:
                break
        if not (solo_resumen and inicio is None and limite is None):
            filas.sort(key=lambda r: (interpretar_fecha(r["fecha_prueba"]) or datetime.min.replace(tzinfo=timezone.utc), r["test_id"]), reverse=True)
        if limite is not None:
            filas = filas[:limite]
        if exportar_csv:
            salida = io.StringIO()
            campos = ["fecha_prueba", "collar_id", "test_id", "version", "mode", "modo",
                      "data_confirmados", "reintentos_acks", "reintentos_end", "saved_tx",
                      "reintentos_saved", "nacks", "reenvios_selectivos", "duracion_tx_ms", "duracion_tx_s"]
            escritor = csv.DictWriter(salida, fieldnames=campos, extrasaction="ignore")
            escritor.writeheader()
            # Cronología ascendente para el procesamiento experimental en MATLAB.
            for r in sorted(filas, key=lambda f: (interpretar_fecha(f["fecha_prueba"]) or datetime.max.replace(tzinfo=timezone.utc), f["test_id"])):
                escritor.writerow({**r, "modo": "Usuario" if r["mode"] == 1 else "Investigador",
                                   "duracion_tx_s": f"{r['duracion_tx_ms']/1000:.3f}"})
            return Response(salida.getvalue().encode("utf-8-sig"), mimetype="text/csv",
                            headers={"Content-Disposition": f"attachment; filename=comunicacion_lora_{periodo}_{modo}.csv",
                                     "Cache-Control": "no-store"})
        n = len(filas)
        saved = [r["reintentos_saved"] for r in filas if r["reintentos_saved"] is not None]
        data = sum(r["data_confirmados"] for r in filas)
        ack = sum(r["reintentos_acks"] for r in filas)
        resumen = {"total_pruebas": n, "data_confirmados": data,
                   "reintentos_acks": ack,
                   "tasa_ack": 100*data/(data+ack) if data+ack else None,
                   "reintentos_end": sum(r["reintentos_end"] for r in filas),
                   "reintentos_saved": sum(saved) if saved else None,
                   "muestras_saved": len(saved),
                   "nacks": sum(r["nacks"] for r in filas),
                   "reenvios_selectivos": sum(r["reenvios_selectivos"] for r in filas),
                   "duracion_media_ms": sum(r["duracion_tx_ms"] for r in filas)/n if n else None,
                   "duracion_min_ms": min((r["duracion_tx_ms"] for r in filas), default=None),
                   "duracion_max_ms": max((r["duracion_tx_ms"] for r in filas), default=None)}
        if solo_resumen:
            return jsonify({"resumen": resumen})
        return jsonify({"resumen": resumen, "pruebas": filas})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except (requests.RequestException, RuntimeError):
        app.logger.exception("Error consultando estadísticas LoRa")
        return jsonify({"error": "No se pudieron consultar las estadísticas LoRa"}), 502


# ============================================================
# ENSAYOS DE ALCANCE LORA - independientes del protocolo normal
# ============================================================

def alcance_num(v, campo, minimo, maximo, entero=False):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ValueError(f"{campo} inválido")
    if entero and type(v) is not int:
        raise ValueError(f"{campo} debe ser entero")
    if not minimo <= v <= maximo:
        raise ValueError(f"{campo} fuera de rango")
    return int(v) if entero else float(v)


def alcance_texto(v, campo, maximo):
    if not isinstance(v, str) or len(v) > maximo:
        raise ValueError(f"{campo} inválido")
    return v.strip() or None


def alcance_paginado(tabla, clave, filtros=None, descendente=False):
    # Cursor por clave: no depende del límite global de filas de PostgREST.
    base = dict(filtros or {})
    base.update(select="*", order=clave + (".desc" if descendente else ".asc"), limit=500)
    cursor = None
    while True:
        params = dict(base)
        if cursor is not None:
            params[clave] = ("lt." if descendente else "gt.") + str(cursor)
        lote = supabase_get(tabla, params)
        if not lote:
            break
        yield from lote
        siguiente = int(lote[-1][clave])
        if cursor is not None and (siguiente >= cursor if descendente else siguiente <= cursor):
            raise RuntimeError("Cursor de alcance inválido")
        cursor = siguiente
        # No asumir que Supabase respeta el límite solicitado.


# Campañas de alcance autónomas, independientes de las pruebas del PIP.
def alcance_fecha(v):
    if not isinstance(v, str):
        raise ValueError('Fecha inválida')
    try:
        t = datetime.fromisoformat(v.replace("Z", "+00:00"))
        if t.tzinfo is None: raise ValueError()
    except ValueError:
        raise ValueError('Fecha debe incluir zona horaria')
    if t is None or not 2020 <= t.year <= 2106:
        raise ValueError('Fecha inválida')
    return t.astimezone(timezone.utc).isoformat()


def alcance_meta(d):
    eid = alcance_num(d.get('ensayo_id'), 'ensayo_id', 1, 0xffffffff, True)
    lat, lon = d.get('latitud'), d.get('longitud')
    if (lat is None) != (lon is None):
        raise ValueError('Coordenadas incompletas')
    c = dict(id=eid, latitud_receptor=alcance_num(d.get('latitud_receptor'), 'latitud_receptor', -90, 90),
             longitud_receptor=alcance_num(d.get('longitud_receptor'), 'longitud_receptor', -180, 180))
    b = dict(ensayo_id=eid, rafaga=alcance_num(d.get('rafaga'), 'rafaga', 1, 2147483647, True),
             fecha_utc=alcance_fecha(d.get('fecha_utc')),
             latitud=None if lat is None else alcance_num(lat, 'latitud', -90, 90),
             longitud=None if lon is None else alcance_num(lon, 'longitud', -180, 180),
             paquetes_previstos=alcance_num(d.get('paquetes_previstos'), 'paquetes_previstos', 1, 100, True))
    return c, b


def alcance_insertar_unico(tabla, fila, claves):
    verificar_supabase()
    r = requests.post(f'{SUPABASE_URL}/rest/v1/{tabla}', params={'on_conflict': ','.join(claves)},
                      headers={**headers_supabase(escritura=True), 'Prefer':'resolution=ignore-duplicates,return=minimal'},
                      json=fila, timeout=20)
    r.raise_for_status()
    filtro = {k:f'eq.{fila[k]}' for k in claves}
    filas = supabase_get(tabla, {**filtro, 'limit':1})
    if not filas:
        raise RuntimeError('Registro no confirmado')
    return filas[0]


def alcance_guardar_meta(c,b):
    guardada = alcance_insertar_unico('campanas_alcance', c, ['id'])
    for k in ('latitud_receptor','longitud_receptor'):
        if abs(float(guardada[k])-c[k]) > 1e-7:
            raise ValueError('Coordenadas del receptor no coinciden con la campaña')
    guardada = alcance_insertar_unico('rafagas_alcance', b, ['ensayo_id','rafaga'])
    if guardada['paquetes_previstos'] != b['paquetes_previstos'] or alcance_fecha(guardada['fecha_utc']) != b['fecha_utc']:
        raise ValueError('Metadatos de ráfaga no coinciden')
    for k in ('latitud','longitud'):
        a,v=guardada[k],b[k]
        if (a is None)!=(v is None) or (a is not None and abs(float(a)-v)>1e-7):
            raise ValueError('Posición de ráfaga no coincide')
    return guardada


def alcance_distancia(c,b):
    if b['latitud'] is None or b['longitud'] is None:
        return None
    a,z=map(math.radians,(c['latitud_receptor'],b['latitud']))
    dl=math.radians(b['longitud']-c['longitud_receptor'])
    h=math.sin((z-a)/2)**2+math.cos(a)*math.cos(z)*math.sin(dl/2)**2
    return 6371000*2*math.asin(math.sqrt(min(1,max(0,h))))


def alcance_campana(eid):
    filas=supabase_get('campanas_alcance', {'id':f'eq.{eid}','limit':1})
    return filas[0] if filas else None


def alcance_datos(eid):
    c=alcance_campana(eid)
    if not c: return None, []
    grupos=[]
    por_rafaga={}
    for p in alcance_paginado('recepciones_alcance','id',{'ensayo_id':f'eq.{eid}'}):
        por_rafaga.setdefault(p['rafaga'],[]).append(p)
    for b in alcance_paginado('rafagas_alcance','rafaga',{'ensayo_id':f'eq.{eid}'}):
        ps=por_rafaga.get(b['rafaga'],[])
        n=len(ps); total=b['emitidos'] if b['emitidos'] is not None else b['paquetes_previstos']
        # No confundir un registro incompleto con una pérdida confirmada.
        grupos.append(dict(b,distancia_m=alcance_distancia(c,b),recibidos=n,
                           recepcion_pct=100*n/total if total and n<=total else None,
                           rssi_medio=sum(p['rssi_dbm'] for p in ps)/n if n else None,
                           snr_medio=sum(p['snr_db'] for p in ps)/n if n else None,paquetes=ps))
    return c, grupos


@app.route('/api/dragino/alcance', methods=['POST'])
def dragino_alcance():
    if not token_valido(): return jsonify({'error':'Token incorrecto'}),403
    try:
        d=request.get_json(silent=True)
        if not isinstance(d,dict): raise ValueError('JSON inválido')
        c,b=alcance_meta(d)
        n=alcance_num(d.get('numero_paquete'),'numero_paquete',1,b['paquetes_previstos'],True)
        p=dict(ensayo_id=c['id'],rafaga=b['rafaga'],numero_paquete=n,
               recibido_en=alcance_fecha(d.get('recibido_en')),
               rssi_dbm=alcance_num(d.get('rssi_dbm'),'rssi_dbm',-200,0,True),
               snr_db=alcance_num(d.get('snr_db'),'snr_db',-40,40),
               tamano_bytes=alcance_num(d.get('tamano_bytes'),'tamano_bytes',1,255,True))
        guardada=alcance_guardar_meta(c,b)
        if guardada['emitidos'] is not None and n>guardada['emitidos']:
            raise ValueError('Número fuera del registro de emisión')
        alcance_insertar_unico('recepciones_alcance',p,['ensayo_id','rafaga','numero_paquete'])
        return jsonify({'saved':True,'ensayo_id':c['id'],'rafaga':b['rafaga'],'numero_paquete':n})
    except ValueError as e: return jsonify({'error':str(e)}),400
    except (requests.RequestException,RuntimeError):
        app.logger.exception('Error guardando alcance'); return jsonify({'error':'No se confirmó la recepción'}),502


@app.route('/admin/api/alcance', methods=['GET'])
def admin_alcance():
    if not administrador_autenticado(): return jsonify({'error':'No autorizado'}),401
    try:
        lista=[]
        for c in alcance_paginado('campanas_alcance','id'):
            bs=list(alcance_paginado('rafagas_alcance','rafaga',{'ensayo_id':f"eq.{c['id']}"}))
            if not bs: continue
            dist=[alcance_distancia(c,b) for b in bs]
            lista.append(dict(id=c['id'],inicio=min(b['fecha_utc'] for b in bs),distancia_max_m=max((v for v in dist if v is not None),default=None)))
        return jsonify({'ensayos':sorted(lista,key=lambda e:e['inicio'],reverse=True)})
    except (requests.RequestException,RuntimeError):
        app.logger.exception('Error consultando alcance'); return jsonify({'error':'Error de consulta'}),502


@app.route('/admin/api/alcance/<int:ensayo_id>', methods=['GET','DELETE'])
def admin_alcance_detalle(ensayo_id):
    if not administrador_autenticado(): return jsonify({'error':'No autorizado'}),401
    if request.method=='DELETE' and not csrf_valido(): return jsonify({'error':'CSRF inválido'}),403
    try:
        if request.method=='DELETE':
            supabase_delete('campanas_alcance',{'id':f'eq.{ensayo_id}'})
            return jsonify({'deleted':True})
        c,bs=alcance_datos(ensayo_id)
        if not c: return jsonify({'error':'Ensayo inexistente'}),404
        return jsonify({'ensayo':c,'puntos':[{k:v for k,v in b.items() if k!='paquetes'} for b in bs]})
    except (requests.RequestException,RuntimeError):
        app.logger.exception('Error en detalle alcance'); return jsonify({'error':'Error de consulta'}),502


@app.route('/admin/api/alcance/importar', methods=['POST'])
def admin_alcance_importar():
    if not administrador_autenticado(): return jsonify({'error':'No autorizado'}),401
    if not csrf_valido(): return jsonify({'error':'CSRF inválido'}),403
    try:
        f=request.files.get('archivo')
        if not f: raise ValueError('Seleccioná el CSV de la TTGO')
        raw=f.read(2000001)
        if len(raw)>2000000: raise ValueError('CSV demasiado grande')
        filas=list(csv.DictReader(io.StringIO(raw.decode('utf-8-sig'))))
        if not filas or len(filas)>3000: raise ValueError('Cantidad de filas inválida')
        preparados=[]
        for r in filas:
            d={**r}
            for k in ('ensayo_id','rafaga','paquetes_previstos','emitidos'): d[k]=int(r[k])
            for k in ('latitud','longitud','latitud_receptor','longitud_receptor'): d[k]=float(r[k]) if r[k].strip() else None
            c,b=alcance_meta(d)
            emitidos=alcance_num(d['emitidos'],'emitidos',0,b['paquetes_previstos'],True)
            preparados.append((c,b,emitidos))
        for c,b,emitidos in preparados:
            alcance_guardar_meta(c,b)
            filtro={'ensayo_id':f"eq.{c['id']}",'rafaga':f"eq.{b['rafaga']}"}
            ps=supabase_get('recepciones_alcance',{**filtro,'select':'numero_paquete','order':'numero_paquete.desc','limit':1})
            if ps and ps[0]['numero_paquete']>emitidos: raise ValueError('Registro local contradice paquetes recibidos')
            supabase_patch('rafagas_alcance',filtro,{'emitidos':emitidos})
        return jsonify({'importadas':len(preparados)})
    except (ValueError,KeyError,TypeError,UnicodeError) as e: return jsonify({'error':f'CSV inválido: {e}'}),400
    except (requests.RequestException,RuntimeError):
        app.logger.exception('Error importando alcance'); return jsonify({'error':'Importación incompleta; reintentar CSV'}),502


@app.route('/admin/api/alcance/<int:ensayo_id>/csv', methods=['GET'])
def admin_alcance_csv(ensayo_id):
    if not administrador_autenticado(): return jsonify({'error':'No autorizado'}),401
    try:
        c,bs=alcance_datos(ensayo_id)
        if not c: return jsonify({'error':'Ensayo inexistente'}),404
        campos=['ensayo_id','rafaga','fecha_utc','latitud_receptor','longitud_receptor','latitud','longitud','distancia_m','paquetes_previstos','emitidos','recibidos','recepcion_pct','rssi_medio','snr_medio','numero_paquete','emitido','recibido','recibido_en','rssi_dbm','snr_db','tamano_bytes']
        salida=io.StringIO(); w=csv.DictWriter(salida,fieldnames=campos,extrasaction='ignore');w.writeheader()
        for b in bs:
            ps={p['numero_paquete']:p for p in b['paquetes']}
            for n in range(1,b['paquetes_previstos']+1):
                p=ps.get(n); emitido=1 if p else (int(n<=b['emitidos']) if b['emitidos'] is not None else '')
                w.writerow({**c,**b,**(p or {}),'numero_paquete':n,'emitido':emitido,'recibido':1 if p else (0 if emitido==1 else '')})
        return Response(salida.getvalue().encode('utf-8-sig'),mimetype='text/csv',headers={'Content-Disposition':f'attachment; filename=alcance_{ensayo_id}.csv','Cache-Control':'no-store'})
    except (requests.RequestException,RuntimeError):
        app.logger.exception('Error exportando alcance'); return jsonify({'error':'Error de exportación'}),502


# ============================================================
# EJECUCION LOCAL
# ============================================================

if __name__ == "__main__":

    app.run()
