
#ifndef GPS_H
#define GPS_H

#include <Arduino.h>
#include <TinyGPSPlus.h>
#include <HardwareSerial.h>
#include "Config.h"

struct DatosGPS {
  double latitud;
  double longitud;
  uint32_t satelites;
  float hdop;
  bool posicionValida;
};

extern TinyGPSPlus gps;
extern HardwareSerial GPSSerial;
extern DatosGPS datosGPSActuales;

extern bool gpsListo;
extern bool criterioDegradado;
extern bool continuarSinGPS;

enum TipoInicioGPS {
  GPS_INICIO_FRIO,
  GPS_INICIO_CALIENTE
};

enum EstadoAdquisicionGPS {
  GPS_EN_PROCESO,
  GPS_COMPLETO,
  GPS_TIMEOUT
};

// Reloj UTC interno del ESP32 sincronizado a traves del GNSS.
// Sin fecha valida devuelve 0: nunca usar hora de transmision como respaldo.
void inicializarRelojUtc();
uint32_t horaUtcTTGO();
void marcarInicioPruebaMs(uint32_t instanteMs);
void iniciarGPS();
void comenzarAdquisicionGPS(uint8_t bloque, TipoInicioGPS tipo);
EstadoAdquisicionGPS procesarAdquisicionGPS();

bool dormirGPS(uint32_t duracionMs);

uint8_t obtenerPosicionesValidasGPS();

void actualizarGPS();
void actualizarDatosGPS();

bool posicionGPSValida();
uint32_t obtenerSatelites();
float obtenerHDOP();
double obtenerLatitud();
double obtenerLongitud();

void limpiarPosicionesGPS();
void reiniciarInicioGPS();
bool procesarInicioGPS();

#endif
