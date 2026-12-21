#ifndef PIP_LORA_H
#define PIP_LORA_H
#include <Arduino.h>

// Solo para TTGO T-Beam V1.2 con SX1276 y radio en 915 MHz.
// El Heltec debe usar exactamente el mismo protocolo binario.
bool iniciarRadioLoRa();
void apagarRadioLoRa();
bool radioLoRaActiva();
bool recibirOrdenLoRa(uint8_t &modo, uint32_t &ordenId);
bool reenviarEndHastaSaved(uint8_t modo, bool incompleta, uint32_t pruebaId, bool &detener);
bool transmitirPruebaLoRa(uint8_t modo, bool incompleta, uint32_t pruebaId, bool &detener);
// STOP: orden opcional; SAVED puede incluir bandera STOP y se confirma con STOP_ACK.
bool recibirStopLoRa(uint32_t &ordenId);
uint32_t obtenerCancelPendiente();
void limpiarCancelPendiente();
void confirmarCancelLoRa(uint32_t id);
bool persistirCancelConfirmado(uint32_t id);
void confirmarStartLoRa(uint32_t id);
#endif

// Temporizador de silencio consecutivo (ACK/NACK/SAVED validos reinician el reloj).
void iniciarVigilanciaEnlace(bool fueraCobertura);
bool enlaceAgotado();
