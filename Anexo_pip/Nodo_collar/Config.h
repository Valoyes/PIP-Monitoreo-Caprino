
#ifndef PIP_TBEAM_CONFIG_H_INCLUDED
#define PIP_TBEAM_CONFIG_H_INCLUDED

#include <Arduino.h>

// ============================================================
// T-BEAM V1.2 - CONFIGURACION GENERAL
// ============================================================

// I2C - MPU6500
#define SDA_PIN 21
#define SCL_PIN 22

// ============================================================
// CALIBRACION ACELEROMETRO
// ============================================================

const float OFFSET_X =  0.088874f;
const float OFFSET_Y =  0.046299f;
const float OFFSET_Z = -0.083011f;

const float ESCALA_X = 1.006811f;
const float ESCALA_Y = 1.000782f;
const float ESCALA_Z = 0.997192f;

// ============================================================
// BIAS GIROSCOPIO
// ============================================================

const float BIAS_GX = -0.016726f;
const float BIAS_GY = 0.009205f;
const float BIAS_GZ = -0.014478f;

// ============================================================
// MATRIZ DE ROTACION
// ============================================================

const float R[3][3] = {
  { 0.99531943f,  0.00041502f,  0.09663890f },
  { 0.00041502f,  0.99996322f, -0.00856887f },
  {-0.09663890f,  0.00856887f,  0.99528265f }
};

// ============================================================
// GPS NEO-6M
// ============================================================

#define GPS_RX 34
#define GPS_TX 12

const uint32_t GPS_BAUD = 9600;

// ============================================================
// CRITERIOS DE ADQUISICION GPS
// ============================================================

// Tres posiciones por bloque
const uint8_t POSICIONES_GPS_POR_BLOQUE = 3;

// Tres bloques por ciclo completo
const uint8_t BLOQUES_POR_CICLO = 3;

// Total de posiciones a almacenar localmente
const uint8_t POSICIONES_GPS_TOTALES =
    POSICIONES_GPS_POR_BLOQUE * BLOQUES_POR_CICLO;

// Criterio normal
const int SATELITES_OBJETIVO = 3;
const float MAX_HDOP_INICIAL = 3.0f;

// Criterio degradado
const int SATELITES_MINIMOS = 3;

// Se permite HDOP menor a 3.5
const float MAX_HDOP_TIMEOUT = 3.5f;

// Cambio a criterio degradado a los 60 segundos
const uint32_t INICIO_CRITERIO_DEGRADADO_MS = 60000UL;

// Tiempo maximo de busqueda GPS
const uint32_t TIMEOUT_TOTAL_GPS_MS = 120000UL;

// Compatibilidad con funciones existentes
const uint32_t TIMEOUT_GPS_MS = 20000UL;
const uint32_t TIMEOUT_SIN_GPS_MS = 40000UL;

// Estabilizacion
const uint32_t TIEMPO_ESTABILIZACION_MS = 5000UL;

// Diagnostico por puerto serie
const uint32_t INTERVALO_DIAGNOSTICO_MS = 3000UL;

// ============================================================
// IMU MPU6500
// ============================================================

// Frecuencia de muestreo
const uint32_t FRECUENCIA_IMU = 100;

// Periodo entre muestras
const uint32_t PERIODO_IMU_US =
    1000000UL / FRECUENCIA_IMU;

// ============================================================
// VENTANAS DE ADQUISICION
// ============================================================

// 300 muestras a 100 Hz = 3 segundos
const uint16_t NUM_MUESTRAS = 300;

const float DT_IMU =
    1.0f / (float)FRECUENCIA_IMU;

const float GRAVEDAD = 9.80665f;

const uint16_t NUM_BINS =
    NUM_MUESTRAS / 2 + 1;

// ============================================================
// CICLOS DE FUNCIONAMIENTO
// ============================================================

// IMU activa durante 2 minutos y medio
const uint32_t DURACION_ADQUISICION_MS = 150000UL;

// Deep Sleep durante 2 minutos y medio
const uint32_t DURACION_SLEEP_MS = 150000UL;

// 50 ventanas por bloque
const uint32_t VENTANAS_POR_CICLO = 50;

// Tres bloques por prueba; transmision LoRa pendiente
const uint32_t BLOQUES_POR_PRUEBA = 3;

// Total de ventanas por transmision
const uint32_t TOTAL_VENTANAS_CICLO =
    VENTANAS_POR_CICLO * BLOQUES_POR_PRUEBA;

// Recuperar desde el 50 % inclusive (75 de 150 ventanas).
const uint16_t MIN_VENTANAS_RECUPERACION = (TOTAL_VENTANAS_CICLO + 1) / 2;

// Enlace: 10 minutos SIN respuesta valida; fuera de cobertura, sondeo corto.
const uint32_t MAX_SIN_ENLACE_MS = 600000UL;
const uint32_t SONDEO_SIN_ENLACE_MS = 15000UL;
// Reserva conservadora para una prueba nueva, metadatos y operaciones LittleFS.
const size_t RESERVA_NUEVA_PRUEBA_BYTES = 96UL * 1024UL;
// Receptor y Render compatibles con END de conversion por memoria.
const bool HABILITAR_DEGRADACION_INVESTIGADOR = true;

// ============================================================
// CARACTERISTICAS
// ============================================================

const uint8_t NUM_CARACTERISTICAS = 19;

// ============================================================
// ARCHIVOS LITTLEFS
// ============================================================

const char* const ARCHIVO_DATOS =
    "/datos_10min.csv";

const char* const ARCHIVO_RESULTADOS =
    "/resultados_10min.csv";

// ============================================================
// CLASES DEL MODELO
// ============================================================

enum ClaseComportamiento {
  QUIETO = 0,
  ALIMENTANDOSE = 1,
  CAMINANDO = 2,
  MOVIMIENTO_RAPIDO = 3,
  NO_IDENTIFICADO = 4,
  CONDICION_CONFUSA = 5
};

// ============================================================
// INDICES DE CARACTERISTICAS
// ============================================================

enum IndiceCaracteristica {
  MEDIA_AMAG = 0,
  STD_AMAG,
  RMS_AMAG,
  RANGO_P95_P5_AMAG,
  P5_AMAG,
  P95_AMAG,

  MEDIA_GMAG,
  STD_GMAG,
  RMS_GMAG,
  RANGO_P95_P5_GMAG,
  P5_GMAG,
  P95_GMAG,

  VELOCIDAD_PSEUDO,

  FRECUENCIA_DOMINANTE_AMAG,
  ENERGIA_ESPECTRAL_AMAG,

  FRECUENCIA_DOMINANTE_GMAG,
  ENERGIA_ESPECTRAL_GMAG,

  ENTROPIA_ESPECTRAL_AMAG,
  CONCENTRACION_PICO_AMAG
};

#endif
