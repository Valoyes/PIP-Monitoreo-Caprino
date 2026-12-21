#ifndef CARACTERISTICAS_H
#define CARACTERISTICAS_H

#include <Arduino.h>
#include <math.h>

#include "Config.h"
#include "IMU.h"

// ============================================================
// VECTOR DE CARACTERISTICAS
// ============================================================

// Mantiene exactamente el orden utilizado para entrenar
// el modelo en MATLAB.
extern float caracteristicas[NUM_CARACTERISTICAS];

// ============================================================
// BUFFERS AUXILIARES
// ============================================================

// Se declaran globalmente para evitar ocupar demasiada
// memoria del stack durante el calculo.

extern float bufferAmag[NUM_MUESTRAS];
extern float bufferGmag[NUM_MUESTRAS];

extern float bufferAmagOrdenado[NUM_MUESTRAS];
extern float bufferGmagOrdenado[NUM_MUESTRAS];

extern float bufferAmplitudA[NUM_BINS];
extern float bufferPotenciaA[NUM_BINS];

extern float bufferAmplitudG[NUM_BINS];
extern float bufferPotenciaG[NUM_BINS];

// ============================================================
// FUNCION PRINCIPAL
// ============================================================

// Calcula las 19 caracteristicas a partir de las
// 300 muestras almacenadas en muestrasIMU.
void calcular19Caracteristicas();

// ============================================================
// FUNCIONES ESTADISTICAS
// ============================================================

float calcularMedia(
  const float datos[],
  uint16_t cantidad
);

float calcularDesviacionEstandar(
  const float datos[],
  uint16_t cantidad,
  float media
);

float calcularRMS(
  const float datos[],
  uint16_t cantidad
);

void ordenarDatos(
  float datos[],
  uint16_t cantidad
);

float calcularPercentil(
  const float datosOrdenados[],
  uint16_t cantidad,
  float percentil
);

// ============================================================
// PSEUDO-VELOCIDAD
// ============================================================

float calcularVelocidadPseudo(
  const float amag[],
  uint16_t cantidad
);

// ============================================================
// ANALISIS ESPECTRAL
// ============================================================

// Calcula el espectro equivalente al utilizado
// durante el desarrollo del modelo en MATLAB.
void calcularEspectro(
  const float datos[],
  uint16_t cantidad,
  float media,
  float amplitud[],
  float potencia[]
);

// Obtiene:
// - frecuencia dominante
// - energia espectral
// - entropia espectral
// - concentracion del pico
void obtenerCaracteristicasEspectrales(
  const float amplitud[],
  const float potencia[],
  uint16_t numeroBins,
  float &frecuenciaDominante,
  float &energia,
  float &entropia,
  float &concentracionPico
);

// ============================================================
// NOMBRES
// ============================================================

// Devuelve el nombre correspondiente a una de
// las 19 caracteristicas.
const char* nombreCaracteristica(
  uint8_t indice
);

#endif