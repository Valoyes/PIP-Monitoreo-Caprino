#ifndef IMU_H
#define IMU_H

#include <Arduino.h>
#include <Wire.h>

#include "Config.h"

// ============================================================
// ESTRUCTURA DE UNA MUESTRA IMU
// ============================================================

struct MuestraIMU {

  // Acelerometro calibrado y rotado [m/s^2]
  float ax;
  float ay;
  float az;

  // Giroscopio corregido y rotado [grados/s]
  float gx;
  float gy;
  float gz;

  // Magnitudes
  float amag;
  float gmag;
};

// ============================================================
// BUFFER DE UNA VENTANA
// ============================================================

// 300 muestras = 3 segundos a 100 Hz
extern MuestraIMU muestrasIMU[NUM_MUESTRAS];

// ============================================================
// FUNCIONES
// ============================================================

// Inicializa I2C y MPU6500.
// Devuelve true si se encuentra correctamente el sensor.
bool iniciarIMU();

// Lee una muestra del MPU6500,
// aplica calibracion y matriz de rotacion,
// y devuelve los valores finales.
bool leerIMU(MuestraIMU &muestra);

// Aplica la matriz de rotacion R.
void aplicarRotacion(
  float x,
  float y,
  float z,
  float &xRot,
  float &yRot,
  float &zRot
);

#endif