#pragma once
#include <Arduino.h>

// Telemetria PIP V1: estadisticas del protocolo, independiente de IMU/GPS/bateria.
// Los contadores se guardan en LittleFS y solo se cierran al recibir SAVED.
struct EstadisticasLoRa {
  uint32_t pruebaId = 0;
  uint8_t modo = 0;
  uint16_t dataConfirmados = 0;       // Confirmaciones ACK de envios DATA, incluye recuperaciones
  uint16_t reintentosAck = 0;         // Intentos DATA sin ACK que obligaron a reintentar
  uint16_t reintentosEnd = 0;         // END adicionales al primer intento
  uint16_t solicitudesNack = 0;       // NACK de recuperacion selectiva recibidos
  uint16_t paquetesSelectivos = 0;    // Paquetes DATA reenviados tras NACK
  uint32_t duracionMs = 0;           // Primer DATA -> SAVED, tiempo despierto acumulado
};

void estadisticasIniciar(uint32_t pruebaId, uint8_t modo);
void estadisticasReanudar(uint32_t pruebaId, uint8_t modo);
void estadisticasAnotarAck(uint32_t pruebaId);
void estadisticasAnotarReintentoAck(uint32_t pruebaId);
void estadisticasAnotarReintentoEnd(uint32_t pruebaId);
void estadisticasAnotarNack(uint32_t pruebaId);
void estadisticasAnotarSelectivo(uint32_t pruebaId);
bool estadisticasFinalizar(uint32_t pruebaId);
bool estadisticasPausar();

// Cola persistente e independiente de los CSV de monitoreo.
bool estadisticasPrimeraPendiente(EstadisticasLoRa &resultado);
bool estadisticasConfirmarEnvio(uint32_t pruebaId);
