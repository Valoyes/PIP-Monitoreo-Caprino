#ifndef MODELO_ARBOLES_H
#define MODELO_ARBOLES_H

#include <Arduino.h>

bool iniciarModeloArboles();
bool modeloArbolesListo();
uint8_t clasificarModelo(const float caracteristicas[19]);
const char* nombreClase(uint8_t clase);

#endif
