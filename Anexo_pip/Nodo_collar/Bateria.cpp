#include "Bateria.h"

#include <Arduino.h>
#include <Wire.h>
#include <LittleFS.h>
#include "ColaPruebas.h"
#include <esp_sleep.h>
#include <time.h>
#include <stdlib.h>
#include <stdio.h>
#include <stdint.h>
#include <esp_system.h>
#include "GPS.h"
#include "Config.h"
#include <XPowersLib.h>

// ============================================================
// ENSAYO DE AUTONOMIA PIP - INDEPENDIENTE DEL MONITOREO
// Archivo de muestras: /bateria.csv
// Estado redundante: /bat_estado_a.txt y /bat_estado_b.txt
// No se escriben ni borran los CSV de IMU/GPS.
// ============================================================

namespace {

const char *const RUTA_CSV = "/bateria.csv";
const char *const RUTA_BAT_LORA = "/bat_lora_prueba.csv";
const char *const RUTA_ESTADO_A = "/bat_estado_a.txt";
const char *const RUTA_ESTADO_B = "/bat_estado_b.txt";
const uint32_t FIRMA_SLEEP_BAT = 0x42415431UL;
const uint32_t INTERVALO_GUARDADO_MS = 60000UL;       // 1 minuto
const uint64_t INTERVALO_MUESTRA_MS = 600000ULL;    // 10 minutos de uso

RTC_DATA_ATTR uint32_t marcaDeepSleepBat = 0;
RTC_DATA_ATTR uint32_t duracionDeepSleepBatMs = 0;

enum EstadoBat : uint8_t { BAT_SIN_ENSAYO = 0, BAT_ACTIVO = 1, BAT_FINALIZADO = 2 };

struct EstadoPersistido {
  uint32_t secuencia = 0;
  EstadoBat estado = BAT_SIN_ENSAYO;
  uint64_t acumuladoMs = 0;
  uint64_t ultimaMuestraMs = 0;
  uint32_t ensayoId = 0; // Identificador del ensayo conservado entre reinicios.
};

EstadoPersistido datos;
XPowersLibInterface *pmu = nullptr;
bool almacenamientoListo = false;
bool estadoInvalido = false;
uint32_t marcaTiempoMs = 0;
uint32_t ultimoGuardadoMs = 0;

uint32_t fnv1a32(const String &s) {
  uint32_t hash = 2166136261UL;
  for (size_t i = 0; i < s.length(); ++i) {
    hash ^= (uint8_t)s[i];
    hash *= 16777619UL;
  }
  return hash;
}

String serializarEstado(const EstadoPersistido &d) {
  const String p = String("PIPBAT2;") + String(d.secuencia) + ";" +
      String((unsigned)d.estado) + ";" +
      String((uint32_t)(d.acumuladoMs >> 32)) + ";" +
      String((uint32_t)d.acumuladoMs) + ";" +
      String((uint32_t)(d.ultimaMuestraMs >> 32)) + ";" +
      String((uint32_t)d.ultimaMuestraMs) + ";" +
      String(d.ensayoId);
  return p + ";" + String(fnv1a32(p));
}

bool leerEstado(const char *ruta, EstadoPersistido &salida) {
  File f = LittleFS.open(ruta, "r");
  if (!f) return false;
  String linea = f.readStringUntil('\n');
  f.close();
  linea.trim();
  const int pos = linea.lastIndexOf(';');
  if (pos < 0) return false;
  const String contenido = linea.substring(0, pos);
  const String crcTexto = linea.substring(pos + 1);
  if ((uint32_t)strtoul(crcTexto.c_str(), nullptr, 10) != fnv1a32(contenido)) return false;
  // Compatible con archivos de batería PIPBAT1 del firmware anterior.
  const bool version2 = contenido.startsWith("PIPBAT2;");
  if (!version2 && !contenido.startsWith("PIPBAT1;")) return false;
  const int cantidadCampos = version2 ? 7 : 6;
  String campos[7];
  int desde = 8;
  for (int i = 0; i < cantidadCampos; ++i) {
    int hasta = contenido.indexOf(';', desde);
    if (hasta < 0) hasta = (int)contenido.length();
    if (hasta <= desde) return false;
    campos[i] = contenido.substring(desde, hasta);
    desde = hasta + 1;
    if (i < cantidadCampos-1 && hasta == (int)contenido.length()) return false;
    if (i == cantidadCampos-1 && hasta != (int)contenido.length()) return false;
  }
  const uint32_t secuencia = strtoul(campos[0].c_str(), nullptr, 10);
  const unsigned modo = strtoul(campos[1].c_str(), nullptr, 10);
  if (modo > BAT_FINALIZADO) return false;
  const uint64_t alto = strtoul(campos[2].c_str(), nullptr, 10);
  const uint64_t bajo = strtoul(campos[3].c_str(), nullptr, 10);
  const uint64_t ultimaAlto = strtoul(campos[4].c_str(), nullptr, 10);
  const uint64_t ultimaBajo = strtoul(campos[5].c_str(), nullptr, 10);
  salida.secuencia = secuencia;
  salida.estado = (EstadoBat)modo;
  salida.acumuladoMs = (alto << 32) | bajo;
  salida.ultimaMuestraMs = (ultimaAlto << 32) | ultimaBajo;
  salida.ensayoId = version2 ? strtoul(campos[6].c_str(), nullptr, 10) : 0;
  return salida.ultimaMuestraMs <= salida.acumuladoMs;
}

bool guardarEstado() {
  if (!almacenamientoListo || estadoInvalido) return false;
  EstadoPersistido siguiente = datos;
  ++siguiente.secuencia;
  const char *ruta = (siguiente.secuencia & 1U) ? RUTA_ESTADO_A : RUTA_ESTADO_B;
  File f = LittleFS.open(ruta, "w");
  if (!f) return false;
  const String registro = serializarEstado(siguiente);
  const size_t escritos = f.println(registro);
  f.flush();
  f.close();
  if (escritos == 0) return false;
  datos.secuencia = siguiente.secuencia;
  ultimoGuardadoMs = millis();
  return true;
}

// millis() avanza cuando el ESP32 esta despierto. Deep Sleep se suma
// por separado al despertar del temporizador, nunca por diferencia de fechas.
void acumularTiempoDespierto() {
  const uint32_t ahora = millis();
  const uint32_t delta = ahora - marcaTiempoMs;
  marcaTiempoMs = ahora;
  if (datos.estado == BAT_ACTIVO) datos.acumuladoMs += (uint64_t)delta;
}

void configurarPMU() {
  // Habilitar medicion de bateria sin cambiar los canales de alimentacion de GPS/LoRa.
  // Comparten I2C con MPU6050 en SDA=21/SCL=22.
  Wire.begin(SDA_PIN, SCL_PIN);
  pmu = new XPowersAXP2101(Wire, SDA_PIN, SCL_PIN);
  if (!pmu->init()) {
    delete pmu;
    pmu = new XPowersAXP192(Wire, SDA_PIN, SCL_PIN);
    if (!pmu->init()) {
      delete pmu;
      pmu = nullptr;
    }
  }
  if (pmu) {
    pmu->enableBattDetection();
    pmu->enableBattVoltageMeasure();
    Serial.printf("BATERIA: PMU detectado (%s), medicion habilitada\n",
       pmu->getChipModel() == XPOWERS_AXP2101 ? "AXP2101" : "AXP192");
  } else {
    Serial.println("BATERIA: PMU no detectado. El tiempo puede registrarse, pero no el voltaje.");
  }
}

bool leerMedicion(uint16_t &mV, int &porcentaje, int &usb) {
  mV = 0;
  porcentaje = -1;
  usb = -1;
  if (!pmu) return false;
  usb = pmu->isVbusIn() ? 1 : 0;
  if (!pmu->isBatteryConnect()) return false;
  mV = pmu->getBattVoltage();
  if (mV < 2500 || mV > 5000) { mV = 0; return false; }
  const int carga = (int)pmu->getBatteryPercent();
  if (carga >= 0 && carga <= 100) porcentaje = carga;
  return true;
}

bool prepararCSV() {
  if (LittleFS.exists(RUTA_CSV)) return true;
  File f = LittleFS.open(RUTA_CSV, "w");
  if (!f) return false;
  f.println("horas_uso,fecha_utc,voltaje_v,bateria_pct,usb_conectado");
  f.flush(); f.close();
  return true;
}

bool registrarMuestra(bool forzar = false) {
  if (!almacenamientoListo || datos.estado != BAT_ACTIVO) return false;
  if (!forzar && datos.acumuladoMs - datos.ultimaMuestraMs < INTERVALO_MUESTRA_MS)
    return true;
  if (!prepararCSV()) return false;

  uint16_t mV = 0;
  int porcentaje = -1, usb = -1;
  const bool valida = leerMedicion(mV, porcentaje, usb);
  const uint32_t utc = horaUtcTTGO();
  char tiempo[24] = {0};
  if (utc != 0) {
    time_t t = (time_t)utc;
    struct tm utcTm = {};
    if (gmtime_r(&t, &utcTm)) {
      strftime(tiempo, sizeof(tiempo), "%Y-%m-%dT%H:%M:%SZ", &utcTm);
    }
  }

  File f = LittleFS.open(RUTA_CSV, "a");
  if (!f) return false;
  f.print((double)datos.acumuladoMs / 3600000.0, 5);
  f.print(','); f.print(tiempo); f.print(',');
  if (valida) f.print((double)mV / 1000.0, 3);
  f.print(',');
  if (valida && porcentaje >= 0) f.print(porcentaje);
  f.print(',');
  if (usb >= 0) f.print(usb);
  f.println();
  f.flush(); f.close();
  datos.ultimaMuestraMs = datos.acumuladoMs;
  if (!guardarEstado()) {
    Serial.println("BATERIA: aviso, no se guardo el marcador de la muestra.");
  }
  return true;
}

void mostrarEstado() {
  acumularTiempoDespierto();
  Serial.println("\n========== ENSAYO DE BATERIA ==========");
  Serial.print("Estado: ");
  Serial.println(estadoInvalido ? "ERROR ARCHIVO ESTADO" :
       datos.estado == BAT_ACTIVO ? "ACTIVO" :
       datos.estado == BAT_FINALIZADO ? "FINALIZADO" : "SIN ENSAYO");
  Serial.printf("Uso acumulado: %.3f horas\n", (double)datos.acumuladoMs / 3600000.0);
  uint16_t mv=0; int pct=-1, usb=-1;
  if (leerMedicion(mv,pct,usb)) {
    Serial.printf("Bateria: %.3f V | ", mv/1000.0);
    if(pct >= 0) Serial.printf("%d %% estimado\n", pct);
    else Serial.println("porcentaje no disponible");
  } else Serial.println("Bateria: voltaje no disponible");
  if (usb >= 0) Serial.printf("USB conectado: %s\n", usb ? "SI" : "NO");
  Serial.println("=======================================");
}

void exportarCSV() {
  File f = LittleFS.open(RUTA_CSV, "r");
  if (!f) { Serial.println("BATERIA: todavia no hay CSV."); return; }
  Serial.println("=== INICIO CSV BATERIA ===");
  while (f.available()) Serial.write((uint8_t)f.read());
  f.close();
  Serial.println("=== FIN CSV BATERIA ===");
}

bool borrarArchivosBateria() {
  if (FSPrueba.exists(RUTA_BAT_LORA) && !FSPrueba.remove(RUTA_BAT_LORA)) return false;
  if (LittleFS.exists(RUTA_CSV) && !LittleFS.remove(RUTA_CSV)) return false;
  if (LittleFS.exists(RUTA_ESTADO_A) && !LittleFS.remove(RUTA_ESTADO_A)) return false;
  if (LittleFS.exists(RUTA_ESTADO_B) && !LittleFS.remove(RUTA_ESTADO_B)) return false;
  return true;
}


// Se activa al comenzar un bloque de monitoreo, no al conectar USB.
// Un ensayo activo conserva ID y contador incluso entre pruebas y Deep Sleep.
// Si se finalizo manualmente, el siguiente bloque inicia otro ensayo.
bool asegurarEnsayoAutomatico() {
  if (!almacenamientoListo || estadoInvalido) return false;
  if (datos.estado == BAT_ACTIVO) return datos.ensayoId != 0;

  const EstadoPersistido anterior = datos;
  // Conservar un CSV previo (finalizado o sin estado), nunca sobrescribirlo.
  if (LittleFS.exists(RUTA_CSV)) {
    const String archivo = String("/bateria_") + String(anterior.ensayoId) +
        "_" + String(esp_random()) + ".csv";
    if (LittleFS.exists(archivo.c_str()) ||
        !LittleFS.rename(RUTA_CSV, archivo.c_str())) {
      Serial.println("BATERIA: ERROR conservando CSV anterior.");
      return false;
    }
  }
  datos = EstadoPersistido();
  datos.secuencia = anterior.secuencia; // mantener el orden de copias A/B
  datos.estado = BAT_ACTIVO;
  do { datos.ensayoId = esp_random(); }
  while (datos.ensayoId == 0 || datos.ensayoId == anterior.ensayoId);
  marcaTiempoMs = millis();
  marcaDeepSleepBat = 0;
  duracionDeepSleepBatMs = 0;
  if (!guardarEstado()) {
    datos = anterior;
    Serial.println("BATERIA: ERROR persistiendo inicio automatico.");
    return false;
  }
  Serial.printf("BATERIA: ensayo AUTOMATICO iniciado id=%lu\n",
                (unsigned long)datos.ensayoId);
  if (!registrarMuestra(true))
    Serial.println("BATERIA: aviso, no se pudo guardar la referencia CSV.");
  return true;
}

}  // namespace

void iniciarModuloBateria() {
  almacenamientoListo = true; // llamar solo despues de iniciarAlmacenamiento().
  marcaTiempoMs = millis();
  ultimoGuardadoMs = millis();
  EstadoPersistido a, b;
  const bool hayA = leerEstado(RUTA_ESTADO_A, a);
  const bool hayB = leerEstado(RUTA_ESTADO_B, b);
  if (hayA && hayB) datos = (int32_t)(a.secuencia - b.secuencia) > 0 ? a : b;
  else if (hayA) datos = a;
  else if (hayB) datos = b;
  else if (LittleFS.exists(RUTA_ESTADO_A) || LittleFS.exists(RUTA_ESTADO_B)) {
    estadoInvalido = true;
    Serial.println("BATERIA: estado ilegible; conservado. BAT_REINICIAR permite borrarlo.");
  }

  if (!estadoInvalido && datos.estado == BAT_ACTIVO &&
      esp_sleep_get_wakeup_cause() == ESP_SLEEP_WAKEUP_TIMER &&
      marcaDeepSleepBat == FIRMA_SLEEP_BAT &&
      duracionDeepSleepBatMs > 0 && duracionDeepSleepBatMs <= 3600000UL) {
    datos.acumuladoMs += duracionDeepSleepBatMs;
    // Evitar acreditar dos veces el mismo descanso en un reinicio posterior.
    if (!guardarEstado()) Serial.println("BATERIA: no se pudo guardar Deep Sleep acumulado.");
  }
  marcaDeepSleepBat = 0;
  duracionDeepSleepBatMs = 0;
  configurarPMU();
  // Migracion de un ensayo activo creado con PIPBAT1.
  if (datos.estado == BAT_ACTIVO && !estadoInvalido && datos.ensayoId == 0) {
    datos.ensayoId = esp_random();
    if (datos.ensayoId == 0) datos.ensayoId = 1;
    if (!guardarEstado()) Serial.println("BATERIA: error persistiendo ID de ensayo.");
  }
  if (datos.estado == BAT_ACTIVO && !estadoInvalido) {
    // En un nuevo encendido (no Deep Sleep), tomar una lectura de referencia.
    // Durante los 150 s de Deep Sleep se conserva el muestreo cada 10 min.
    if (esp_sleep_get_wakeup_cause() != ESP_SLEEP_WAKEUP_TIMER)
      registrarMuestra(true);
    else
      registrarMuestra();
    Serial.println("BATERIA: ensayo activo recuperado de LittleFS.");
  }
}

void actualizarModuloBateria(bool permitirMedicion) {
  if (!almacenamientoListo || estadoInvalido || datos.estado != BAT_ACTIVO) return;
  acumularTiempoDespierto();
  if (millis() - ultimoGuardadoMs >= INTERVALO_GUARDADO_MS) {
    if (!guardarEstado()) Serial.println("BATERIA: ERROR guardando contador.");
  }
  // No leer el PMU mientras la tarea de muestreo IMU usa I2C a 100 Hz.
  if (permitirMedicion &&
      datos.acumuladoMs - datos.ultimaMuestraMs >= INTERVALO_MUESTRA_MS) {
    if (!registrarMuestra()) Serial.println("BATERIA: ERROR registrando muestra.");
  }
}

void prepararDeepSleepBateria(uint32_t duracionMs) {
  marcaDeepSleepBat = 0;
  duracionDeepSleepBatMs = 0;
  if (!almacenamientoListo || estadoInvalido || datos.estado != BAT_ACTIVO) return;
  acumularTiempoDespierto();
  // El archivo de estado se guarda ANTES de que el ESP32 se duerma.
  if (!guardarEstado()) {
    Serial.println("BATERIA: ERROR guardando contador antes de Deep Sleep.");
    return;
  }
  if (datos.acumuladoMs - datos.ultimaMuestraMs >= INTERVALO_MUESTRA_MS)
    registrarMuestra();
  duracionDeepSleepBatMs = duracionMs;
  marcaDeepSleepBat = FIRMA_SLEEP_BAT;
}

bool atenderComandoBateria(const String &comando) {
  if (!comando.startsWith("BAT_")) return false;
  if (!almacenamientoListo) {
    Serial.println("BATERIA: LittleFS no esta listo.");
    return true;
  }
  if (comando == "BAT_ESTADO") {
    mostrarEstado();
  } else if (comando == "BAT_EXPORTAR") {
    acumularTiempoDespierto();
    if (datos.estado == BAT_ACTIVO) guardarEstado();
    exportarCSV();
  } else if (comando == "BAT_REINICIAR" || comando == "BAT_INICIAR") {
    // Eliminar solo /bateria.csv y /bat_estado_*.txt.
    if (!borrarArchivosBateria()) {
      Serial.println("BATERIA: ERROR borrando los archivos del ensayo.");
      return true;
    }
    datos = EstadoPersistido();
    estadoInvalido = false;
    marcaDeepSleepBat = 0;
    duracionDeepSleepBatMs = 0;
    marcaTiempoMs = millis();
    ultimoGuardadoMs = millis();
    if (comando == "BAT_INICIAR") {
      datos.estado = BAT_ACTIVO;
      datos.ensayoId = esp_random();
      if (datos.ensayoId == 0) datos.ensayoId = 1;
      if (!guardarEstado() || !prepararCSV() || !registrarMuestra(true)) {
        Serial.println("BATERIA: ERROR iniciando el ensayo; revisar LittleFS / PMU.");
      } else {
        Serial.println("BATERIA: ensayo NUEVO iniciado en 0 horas.");
      }
    } else {
      Serial.println("BATERIA: ensayo borrado (solo archivos de bateria).");
    }
  } else if (comando == "BAT_FINALIZAR") {
    if (datos.estado != BAT_ACTIVO || estadoInvalido) {
      Serial.println("BATERIA: no hay ensayo activo.");
    } else {
      acumularTiempoDespierto();
      registrarMuestra(true);
      datos.estado = BAT_FINALIZADO;
      if (!guardarEstado()) Serial.println("BATERIA: ERROR guardando finalizacion.");
      else Serial.println("BATERIA: ensayo finalizado; CSV conservado.");
    }
  } else {
    Serial.println("Comandos: BAT_INICIAR | BAT_ESTADO | BAT_EXPORTAR | BAT_FINALIZAR | BAT_REINICIAR");
  }
  return true;
}

// ============================================================
// TELEMETRIA AUTOMATICA LORA: 1 muestra al inicio de cada bloque GPS.
// /bat_lora_prueba.csv pertenece SOLO a la prueba de monitoreo en curso.
// /bateria.csv y PIPBAT2 se conservan al borrar una prueba.
// ============================================================
bool limpiarTelemetriaBateriaPrueba() {
  return !FSPrueba.exists(RUTA_BAT_LORA) || FSPrueba.remove(RUTA_BAT_LORA);
}

bool registrarTelemetriaBateriaBloque(uint8_t bloque) {
  if (bloque < 1 || bloque > 3 || !almacenamientoListo) return false;
  // Inicio automatico: no requiere BAT_INICIAR ni conexion USB.
  if (!asegurarEnsayoAutomatico()) return false;
  acumularTiempoDespierto();
  uint16_t mv = 0;
  int pct = -1, usb = -1;
  leerMedicion(mv, pct, usb);
  const uint32_t segundos = (uint32_t)(datos.acumuladoMs / 1000ULL);
  File f = FSPrueba.open(RUTA_BAT_LORA, "a");
  if (!f) return false;
  // bloque;ensayo_id;mV;porcentaje;USB;segundosUso
  const size_t escritos = f.printf("%u;%lu;%u;%u;%u;%lu\n",
      (unsigned)bloque, (unsigned long)datos.ensayoId,
      (unsigned)mv, (unsigned)(pct >= 0 ? pct : 255),
      (unsigned)(usb >= 0 ? usb : 2), (unsigned long)segundos);
  f.flush(); f.close();
  if (escritos > 0) {
    Serial.printf("BATERIA LoRa: bloque=%u id=%lu mV=%u pct=%d USB=%d uso_s=%lu\n",
        (unsigned)bloque, (unsigned long)datos.ensayoId, (unsigned)mv,
        pct, usb, (unsigned long)segundos);
  }
  return escritos > 0;
}

uint32_t leerTelemetriaBateriaPrueba(MedicionBateriaLoRa muestras[3]) {
  for (int i = 0; i < 3; ++i) muestras[i] = MedicionBateriaLoRa();
  File f = FSPrueba.open(RUTA_BAT_LORA, "r");
  if (!f) return 0;
  uint32_t ensayoId = 0;
  bool usados[3] = {false, false, false};
  while (f.available()) {
    String linea = f.readStringUntil('\n');
    linea.trim();
    unsigned bloque=0, mv=0, pct=255, usb=2;
    unsigned long id=0, secs=0;
    if (sscanf(linea.c_str(), "%u;%lu;%u;%u;%u;%lu",
               &bloque, &id, &mv, &pct, &usb, &secs) != 6) continue;
    if (bloque < 1 || bloque > 3 || id == 0 || usados[bloque-1] ||
        (ensayoId && ensayoId != id) ||
        (mv != 0 && (mv < 2000 || mv > 5000)) ||
        (pct > 100 && pct != 255) || usb > 2 || secs == 0xFFFFFFFFUL) continue;
    if (!ensayoId) ensayoId = (uint32_t)id;
    usados[bloque-1] = true;
    MedicionBateriaLoRa &m = muestras[bloque-1];
    m.milivoltios = mv;
    m.porcentaje = (uint8_t)pct;
    m.usb = (uint8_t)usb;
    m.segundosUso = (uint32_t)secs;
  }
  f.close();
  return ensayoId;
}
