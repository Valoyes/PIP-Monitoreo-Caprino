#include "EstadisticasLoRa.h"
#include <LittleFS.h>
#include "ColaPruebas.h"
#include <stdio.h>
#include <stdint.h>
#include <string.h>

namespace {
const char *const ACTUAL = "/lora_stats_actual.txt";
const char *const ACTUAL_TMP = "/lora_stats_actual.tmp";
const char *const PENDIENTES = "/lora_stats_pendientes.csv";
const char *const PENDIENTES_TMP = "/lora_stats_pendientes.tmp";
EstadisticasLoRa actual;
bool activa = false;
uint32_t ultimaActualizacionMs = 0;

uint16_t saturarIncremento(uint16_t n) { return n == UINT16_MAX ? n : (uint16_t)(n+1); }

void avanzarReloj() {
  if (!activa) return;
  const uint32_t ahora = millis();
  const uint32_t delta = (uint32_t)(ahora - ultimaActualizacionMs);
  ultimaActualizacionMs = ahora;
  actual.duracionMs = (UINT32_MAX - actual.duracionMs < delta) ? UINT32_MAX : actual.duracionMs + delta;
}

// Un renglon; sin String dinamico para permitir reenviarlo exactamente.
String serializar(const EstadisticasLoRa &e) {
  char linea[160];
  snprintf(linea, sizeof(linea), "1,%lu,%u,%u,%u,%u,%u,%u,%lu",
           (unsigned long)e.pruebaId,
           (unsigned)e.modo,
           (unsigned)e.dataConfirmados,
           (unsigned)e.reintentosAck,
           (unsigned)e.reintentosEnd,
           (unsigned)e.solicitudesNack,
           (unsigned)e.paquetesSelectivos,
           (unsigned long)e.duracionMs);
  return String(linea);
}

bool parsear(const String &linea, EstadisticasLoRa &e) {
  unsigned ver=0, modo=0, ackok=0, ackret=0, endret=0, nack=0, select=0;
  unsigned long id=0, duracion=0;
  int fin=0;
  if (sscanf(linea.c_str(), "%u,%lu,%u,%u,%u,%u,%u,%u,%lu%n",
             &ver, &id, &modo, &ackok, &ackret, &endret, &nack, &select, &duracion, &fin)!=9) return false;
  if (fin != (int)linea.length() || ver != 1 || !id || modo < 1 || modo > 2 ||
      ackok>UINT16_MAX || ackret>UINT16_MAX || endret>UINT16_MAX ||
      nack>UINT16_MAX || select>UINT16_MAX) return false;
  e.pruebaId=(uint32_t)id;
  e.modo=(uint8_t)modo;
  e.dataConfirmados=(uint16_t)ackok;
  e.reintentosAck=(uint16_t)ackret;
  e.reintentosEnd=(uint16_t)endret;
  e.solicitudesNack=(uint16_t)nack;
  e.paquetesSelectivos=(uint16_t)select;
  e.duracionMs=(uint32_t)duracion;
  return true;
}

bool guardarActual() {
  File f=FSPrueba.open(ACTUAL_TMP,"w");
  if (!f) return false;
  const String linea=serializar(actual);
  const bool ok=f.println(linea)>0;
  f.flush(); f.close();
  if (!ok) return false;
  // rename atomico dentro de LittleFS; el contador no se pierde si falla una escritura.
  if (!FSPrueba.rename(ACTUAL_TMP,ACTUAL)) return false;
  return true;
}

bool cargarActual(uint32_t id, uint8_t modo) {
  File f=FSPrueba.open(ACTUAL,"r");
  if (!f) return false;
  String linea=f.readStringUntil('\n');f.close();linea.trim();
  EstadisticasLoRa e;
  if (!parsear(linea,e) || e.pruebaId!=id || e.modo!=modo) return false;
  actual=e;activa=true;ultimaActualizacionMs=millis();
  return true;
}

bool colaContiene(uint32_t id) {
  File f=LittleFS.open(PENDIENTES,"r");
  if (!f) return false;
  while (f.available()) {
    String l=f.readStringUntil('\n');l.trim();
    EstadisticasLoRa e;
    if (parsear(l,e) && e.pruebaId==id) {f.close();return true;}
  }
  f.close(); return false;
}
}

void estadisticasIniciar(uint32_t id, uint8_t modo) {
  if (!id || (modo!=1 && modo!=2)) return;
  if (!cargarActual(id,modo)) {
    actual=EstadisticasLoRa();actual.pruebaId=id;actual.modo=modo;
    activa=true;ultimaActualizacionMs=millis();
    if (!guardarActual()) Serial.println("STATS: no se pudo iniciar registro en LittleFS");
  }
}
void estadisticasReanudar(uint32_t id, uint8_t modo) {
  if (!id || (modo!=1 && modo!=2)) return;
  if (!cargarActual(id,modo)) {
    // Si no habia estadisticas (firmware antiguo), se registran desde la recuperacion.
    estadisticasIniciar(id,modo);
    Serial.println("STATS: estadisticas previas no disponibles; duracion parcial");
  }
}
void estadisticasAnotarAck(uint32_t id) {
  if (!activa || actual.pruebaId!=id) return;
  avanzarReloj();actual.dataConfirmados=saturarIncremento(actual.dataConfirmados);
  if (!guardarActual()) Serial.println("STATS: error guardando ACK");
}
void estadisticasAnotarReintentoAck(uint32_t id) {
  if (!activa || actual.pruebaId!=id) return;
  avanzarReloj();actual.reintentosAck=saturarIncremento(actual.reintentosAck);
  if (!guardarActual()) Serial.println("STATS: error guardando reintento ACK");
}
void estadisticasAnotarReintentoEnd(uint32_t id) {
  if (!activa || actual.pruebaId!=id) return;
  avanzarReloj();actual.reintentosEnd=saturarIncremento(actual.reintentosEnd);
  if (!guardarActual()) Serial.println("STATS: error guardando reintento END");
}
void estadisticasAnotarNack(uint32_t id) {
  if (!activa || actual.pruebaId!=id) return;
  avanzarReloj();actual.solicitudesNack=saturarIncremento(actual.solicitudesNack);
  if (!guardarActual()) Serial.println("STATS: error guardando NACK");
}
void estadisticasAnotarSelectivo(uint32_t id) {
  if (!activa || actual.pruebaId!=id) return;
  avanzarReloj();actual.paquetesSelectivos=saturarIncremento(actual.paquetesSelectivos);
  if (!guardarActual()) Serial.println("STATS: error guardando reenvio selectivo");
}
bool estadisticasPausar() {
  if (!activa) return true;
  avanzarReloj();
  if(!guardarActual()) return false;
  activa=false;
  return true;
}
bool estadisticasFinalizar(uint32_t id) {
  if (!activa || actual.pruebaId!=id) return false;
  avanzarReloj();
  if (!colaContiene(id)) {
    File f=LittleFS.open(PENDIENTES,"a");
    if (!f || f.println(serializar(actual))==0) {
      Serial.println("STATS: ERROR guardando pendientes, conservando estado de la prueba");
      if (f) f.close();
      guardarActual();return false;
    }
    f.flush();f.close();
  }
  if(FSPrueba.exists(ACTUAL) && !FSPrueba.remove(ACTUAL)) return false;
  activa=false;
  Serial.printf("STATS: prueba %lu: ACK_reint=%u END_reint=%u NACK=%u SELECT=%u T=%lu ms\n",
      (unsigned long)id,(unsigned)actual.reintentosAck,(unsigned)actual.reintentosEnd,
      (unsigned)actual.solicitudesNack,(unsigned)actual.paquetesSelectivos,(unsigned long)actual.duracionMs);
  return true;
}
bool estadisticasPrimeraPendiente(EstadisticasLoRa &e) {
  File f=LittleFS.open(PENDIENTES,"r");
  if (!f) return false;
  while (f.available()) {
    String linea=f.readStringUntil('\n');linea.trim();
    if (parsear(linea,e)) {f.close();return true;}
  }
  f.close();return false;
}
bool estadisticasConfirmarEnvio(uint32_t id) {
  File entrada=LittleFS.open(PENDIENTES,"r");
  if (!entrada) return false;
  File salida=LittleFS.open(PENDIENTES_TMP,"w");
  if (!salida) {entrada.close();return false;}
  bool quitado=false,ok=true;
  while (entrada.available()) {
    String linea=entrada.readStringUntil('\n');linea.trim();
    EstadisticasLoRa e;
    if (!quitado && parsear(linea,e) && e.pruebaId==id) {quitado=true;continue;}
    if (linea.length() && salida.println(linea)==0) ok=false;
  }
  salida.flush();salida.close();entrada.close();
  if (!ok || !quitado || !LittleFS.rename(PENDIENTES_TMP,PENDIENTES)) return false;
  return true;
}
