#include "ModosTrabajo.h"
#include <LittleFS.h>
#include "ColaPruebas.h"

bool modoTrabajoValido(uint8_t modo) { return modo == MODO_USUARIO || modo == MODO_INVESTIGADOR; }
const char* nombreModoTrabajo(uint8_t modo) {
  return modo == MODO_USUARIO ? "USUARIO" : modo == MODO_INVESTIGADOR ? "INVESTIGADOR" : "INVALIDO";
}

// Proyeccion CSV: evita cargar todas las ventanas en RAM.
static bool campoCSV(const String& linea, uint8_t indice, String& salida) {
  uint8_t campo = 0;
  size_t inicio = 0;
  for (size_t i = 0; i <= linea.length(); ++i) {
    if (i == linea.length() || linea[i] == ',') {
      if (campo == indice) { salida = linea.substring(inicio, i); return true; }
      inicio = i + 1;
      ++campo;
    }
  }
  return false;
}

static bool imprimirGPS(Print& destino, bool investigador) {
  File archivo = FSPrueba.open("/gps.csv", "r");
  if (!archivo) return false;
  destino.println(investigador ? "GPS,bloque,latitud,longitud,hdop" : "GPS,bloque,latitud,longitud");
  uint16_t total = 0;
  while (archivo.available()) {
    String linea = archivo.readStringUntil('\n'); linea.trim();
    String tipo, bloque, lat, lon, hdop;
    if (!campoCSV(linea, 1, tipo) || tipo != "POSICION" ||
        !campoCSV(linea, 2, bloque) || !campoCSV(linea, 5, hdop) ||
        !campoCSV(linea, 6, lat) || !campoCSV(linea, 7, lon)) continue;
    destino.print("GPS,"); destino.print(bloque); destino.print(',');
    destino.print(lat); destino.print(','); destino.print(lon);
    if (investigador) { destino.print(','); destino.print(hdop); }
    destino.println(); ++total;
  }
  archivo.close();
  return total > 0;
}

static bool imprimirIMU(Print& destino, bool investigador) {
  File archivo = FSPrueba.open("/ventanas.csv", "r");
  if (!archivo) return false;
  destino.print("IMU,ventana,clase");
  if (investigador) {
    for (uint8_t i = 1; i <= 19; ++i) { destino.print(",caracteristica_"); destino.print(i); }
  }
  destino.println();
  uint16_t total = 0;
  while (archivo.available()) {
    String linea = archivo.readStringUntil('\n'); linea.trim();
    String ventana, clase, valor;
    if (!campoCSV(linea, 1, ventana) || !campoCSV(linea, 3, clase) ||
        ventana.length() == 0 || clase.length() == 0) continue;
    // Ignorar la cabecera CSV.
    if (ventana[0] < '0' || ventana[0] > '9') continue;
    destino.print("IMU,"); destino.print(ventana); destino.print(','); destino.print(clase);
    if (investigador) {
      // En ventanas.csv las 19 caracteristicas comienzan en la columna 12 (indice 12).
      bool completo = true;
      for (uint8_t i = 0; i < 19; ++i) {
        if (!campoCSV(linea, (uint8_t)(12 + i), valor)) { completo = false; break; }
        destino.print(','); destino.print(valor);
      }
      if (!completo) { archivo.close(); return false; }
    }
    destino.println(); ++total;
  }
  archivo.close();
  return total > 0;
}

bool prepararDatosModo(uint8_t modo, Print& destino) {
  if (!modoTrabajoValido(modo)) return false;
  destino.print("MODO,"); destino.println(nombreModoTrabajo(modo));
  bool gps = imprimirGPS(destino, modo == MODO_INVESTIGADOR);
  bool imu = imprimirIMU(destino, modo == MODO_INVESTIGADOR);
  return gps && imu;
}
