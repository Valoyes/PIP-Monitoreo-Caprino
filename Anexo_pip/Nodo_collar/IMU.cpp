#include "IMU.h"
#include <math.h>

// ============================================================
// MPU6500 - ACCESO DIRECTO I2C
// ============================================================

static uint8_t direccionMPU = 0;

static bool escribirRegistro(uint8_t reg, uint8_t valor) {
  Wire.beginTransmission(direccionMPU);
  Wire.write(reg);
  Wire.write(valor);
  return Wire.endTransmission() == 0;
}

static bool leerRegistros(uint8_t reg, uint8_t* datos, uint8_t cantidad) {
  Wire.beginTransmission(direccionMPU);
  Wire.write(reg);
  if (Wire.endTransmission(false) != 0) return false;

  if (Wire.requestFrom(direccionMPU, cantidad) != cantidad ||
      Wire.available() < cantidad) {
    while (Wire.available()) Wire.read();
    return false;
  }

  for (uint8_t i = 0; i < cantidad; ++i) {
    datos[i] = (uint8_t)Wire.read();
  }
  return true;
}

static int16_t leerEntero16(const uint8_t* datos) {
  return (int16_t)(((uint16_t)datos[0] << 8) | datos[1]);
}

// ============================================================
// BUFFER DE UNA VENTANA
// ============================================================

MuestraIMU muestrasIMU[NUM_MUESTRAS];

// ============================================================
// INICIALIZAR IMU
// ============================================================

bool iniciarIMU() {
  Wire.begin(SDA_PIN, SCL_PIN);
  // Conservar la frecuencia I2C del firmware general.
  Wire.setClock(400000);

  const uint8_t direcciones[] = {0x68, 0x69};
  bool encontrado = false;
  for (uint8_t i = 0; i < 2; ++i) {
    direccionMPU = direcciones[i];
    uint8_t id = 0;
    if (leerRegistros(0x75, &id, 1) && id == 0x70) {
      encontrado = true;
      break;
    }
  }
  if (!encontrado) {
    Serial.println("ERROR: MPU6500 no encontrado (WHO_AM_I 0x70).");
    return false;
  }

  if (!escribirRegistro(0x6B, 0x80)) return false; // Reset IMU
  delay(100);
  if (!escribirRegistro(0x6B, 0x01)) return false; // Activar IMU, reloj auto
  delay(100);
  if (!escribirRegistro(0x6C, 0x00)) return false; // Habilitar seis ejes
  if (!escribirRegistro(0x1B, 0x00)) return false; // Gyro +/-250 grados/s, DLPF habilitado
  if (!escribirRegistro(0x1C, 0x00)) return false; // Accel +/-2 g
  // Equivalente mas cercano al DLPF de 44 Hz del MPU6050.
  if (!escribirRegistro(0x1A, 0x03)) return false; // DLPF gyro 41 Hz
  if (!escribirRegistro(0x1D, 0x03)) return false; // DLPF accel 41 Hz
  if (!escribirRegistro(0x19, 0x09)) return false; // 1000/(1+9) = 100 Hz
  delay(1000); // Estabilizacion antes de adquirir el bloque

  Serial.print("MPU6500 inicializado correctamente en 0x");
  Serial.println(direccionMPU, HEX);
  Serial.println("Acelerometro: +/-2 g");
  Serial.println("Giroscopio: +/-250 grados/s");
  Serial.println("Filtro: 41 Hz | ODR: 100 Hz");
  return true;
}

// ============================================================
// MATRIZ DE ROTACION
// ============================================================

void aplicarRotacion(
  float x,
  float y,
  float z,
  float &xRot,
  float &yRot,
  float &zRot
) {

  xRot =
      R[0][0] * x
    + R[0][1] * y
    + R[0][2] * z;

  yRot =
      R[1][0] * x
    + R[1][1] * y
    + R[1][2] * z;

  zRot =
      R[2][0] * x
    + R[2][1] * y
    + R[2][2] * z;
}

// ============================================================
// LEER IMU
// ============================================================

bool leerIMU(MuestraIMU &muestra) {

  // Lectura conjunta: acelerometro, temperatura (no utilizada) y giroscopio.
  uint8_t datos[14];
  if (!leerRegistros(0x3B, datos, sizeof(datos))) return false;

  // Aceleracion en m/s^2 (16384 LSB/g con rango +/-2 g).
  float axRaw = leerEntero16(datos)     * GRAVEDAD / 16384.0f;
  float ayRaw = leerEntero16(datos + 2) * GRAVEDAD / 16384.0f;
  float azRaw = leerEntero16(datos + 4) * GRAVEDAD / 16384.0f;

  // ----------------------------------------------------------
  // CALIBRACION OFFSET + ESCALA
  // ----------------------------------------------------------

  float axCal =
    (axRaw - OFFSET_X) * ESCALA_X;

  float ayCal =
    (ayRaw - OFFSET_Y) * ESCALA_Y;

  float azCal =
    (azRaw - OFFSET_Z) * ESCALA_Z;

  // ----------------------------------------------------------
  // ROTACION
  // ----------------------------------------------------------

  aplicarRotacion(
    axCal,
    ayCal,
    azCal,
    muestra.ax,
    muestra.ay,
    muestra.az
  );

  // ==========================================================
  // GIROSCOPIO
  // ==========================================================

  // 131 LSB/(grado/s) con rango +/-250 grados/s.
  // Convertir a rad/s antes de restar los bias calibrados en rad/s.
  float gxCorregido = (leerEntero16(datos + 8)  / 131.0f) * PI / 180.0f - BIAS_GX;
  float gyCorregido = (leerEntero16(datos + 10) / 131.0f) * PI / 180.0f - BIAS_GY;
  float gzCorregido = (leerEntero16(datos + 12) / 131.0f) * PI / 180.0f - BIAS_GZ;

  // ----------------------------------------------------------
  // ROTACION EN rad/s
  // ----------------------------------------------------------

  float gxRot;
  float gyRot;
  float gzRot;

  aplicarRotacion(
    gxCorregido,
    gyCorregido,
    gzCorregido,
    gxRot,
    gyRot,
    gzRot
  );

  // ----------------------------------------------------------
  // CONVERSION FINAL rad/s -> grados/s
  // ----------------------------------------------------------

  const float RAD_A_GRADOS =
    180.0f / PI;

  muestra.gx =
    gxRot * RAD_A_GRADOS;

  muestra.gy =
    gyRot * RAD_A_GRADOS;

  muestra.gz =
    gzRot * RAD_A_GRADOS;

  // ==========================================================
  // MAGNITUD ACELEROMETRO
  // ==========================================================

  muestra.amag =
    sqrtf(
        muestra.ax * muestra.ax
      + muestra.ay * muestra.ay
      + muestra.az * muestra.az
    );

  // ==========================================================
  // MAGNITUD GIROSCOPIO
  // ==========================================================

  muestra.gmag =
    sqrtf(
        muestra.gx * muestra.gx
      + muestra.gy * muestra.gy
      + muestra.gz * muestra.gz
    );

  return true;
}