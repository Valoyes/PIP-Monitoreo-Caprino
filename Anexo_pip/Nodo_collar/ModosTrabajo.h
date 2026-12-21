#ifndef MODOS_TRABAJO_H
#define MODOS_TRABAJO_H
#include <Arduino.h>

enum ModoTrabajo : uint8_t { MODO_USUARIO = 1, MODO_INVESTIGADOR = 2 };
bool modoTrabajoValido(uint8_t modo);
const char* nombreModoTrabajo(uint8_t modo);
// Prepara el contenido de transmision a partir de LittleFS, sin modificarlo.
// Por ahora el destino es cualquier Print (por ejemplo Serial).
bool prepararDatosModo(uint8_t modo, Print& destino);
#endif
