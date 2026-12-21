#ifndef PIP_BATERIA_H
#define PIP_BATERIA_H

#include <Arduino.h>

// Ensayo de autonomia totalmente independiente del monitoreo PIP.
// Requiere XPowersLib (compatible con AXP2101 y AXP192).
void iniciarModuloBateria();
void actualizarModuloBateria(bool permitirMedicion = true);
void prepararDeepSleepBateria(uint32_t duracionMs);
bool atenderComandoBateria(const String &comando);

// Telemetria de cada bloque: snapshot persistente para reenvios NACK.
// No altera /bateria.csv ni el contador del ensayo.
struct MedicionBateriaLoRa {
  uint16_t milivoltios = 0;    // 0 = sin lectura
  uint8_t porcentaje = 255;   // 255 = desconocido
  uint8_t usb = 2;            // 0=no, 1=si, 2=desconocido
  uint32_t segundosUso = 0xFFFFFFFFUL; // 0xFFFFFFFF=sin ensayo
};
bool limpiarTelemetriaBateriaPrueba();
bool registrarTelemetriaBateriaBloque(uint8_t bloque);
uint32_t leerTelemetriaBateriaPrueba(MedicionBateriaLoRa muestras[3]);

#endif
