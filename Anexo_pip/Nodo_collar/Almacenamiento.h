
#ifndef ALMACENAMIENTO_H
#define ALMACENAMIENTO_H

#include <Arduino.h>
#include <stdint.h>

// ============================================================
// INICIALIZACION Y ARCHIVOS
// ============================================================

bool iniciarAlmacenamiento();
// Revisa los CSV de la carpeta seleccionada (LittleFS ya montado).
bool revisarAlmacenamientoPrueba();

bool existePruebaGuardada();
bool borrarArchivoPrueba();
bool crearArchivoPrueba();
// Proyeccion sin caracteristicas de una prueba finalizada; no modifica GPS,
// tiempos, clases, ID, control ni telemetria de bateria.
bool ventanasCompactadas();
bool compactarVentanasFinalizadas(uint16_t esperadas);

// ============================================================
// RECUPERACION DE DATOS
// ============================================================

uint16_t contarVentanasGuardadas();

uint8_t contarPosicionesGPSGuardadas();

uint8_t contarPosicionesGPSBloque(
  uint8_t bloque
);

bool ventanaYaGuardada(
  uint16_t numeroVentana
);

bool posicionGPSYaGuardada(
  uint8_t bloque,
  uint8_t muestra
);

// ============================================================
// REGISTRO DE EVENTOS
// ============================================================

void guardarEvento(
  const String& evento,
  const String& detalle
);

// UTC real de inicio de prueba; cero indica fecha/hora desconocida.
bool prepararInicioPruebaUtc();
bool guardarInicioPruebaUtc(uint32_t instante);
uint32_t leerInicioPruebaUtc();
// Inicio real de cada adquisicion IMU (bloques 1..3). Cero = desconocido.
bool guardarInicioBloqueImuUtc(uint8_t bloque, uint32_t instante);
uint32_t leerInicioBloqueImuUtc(uint8_t bloque);

// ============================================================
// REGISTRO GPS
// ============================================================

void guardarDiagnosticoGPS();

bool guardarPosicionGPS(
  uint8_t bloque,
  uint8_t muestra,
  double latitud,
  double longitud,
  uint32_t satelites,
  float hdop,
  bool degradado,
  bool validado = true,
  uint32_t unixUtc = 0
);

// ============================================================
// REGISTRO IMU
// ============================================================

bool guardarVentana(
  uint32_t numeroVentana,
  uint32_t intervalo,
  uint8_t clase,
  uint32_t tiempoCaracteristicas,
  uint32_t tiempoModelo,
  uint32_t tiempoTotal,
  uint32_t inicioVentanaUtc = 0
);

// ============================================================
// DESCARGA SERIAL
// ============================================================

void mostrarArchivoGuardado();

#endif
