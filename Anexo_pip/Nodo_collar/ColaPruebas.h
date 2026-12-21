#pragma once
#include <Arduino.h>
#include <LittleFS.h>

// Solo los archivos propios de una prueba pasan por este adaptador.
// Modelo, bateria global, ordenes y STATS pendientes siguen en la raiz.
String rutaPrueba(const char* ruta);
struct ArchivosPrueba {
  File open(const char* ruta, const char* modo = "r") {
    return LittleFS.open(rutaPrueba(ruta).c_str(), modo);
  }
  bool exists(const char* ruta) { return LittleFS.exists(rutaPrueba(ruta).c_str()); }
  bool exists(const String& ruta) { return exists(ruta.c_str()); }
  bool remove(const char* ruta) { return LittleFS.remove(rutaPrueba(ruta).c_str()); }
  bool rename(const char* origen, const char* destino) {
    return LittleFS.rename(rutaPrueba(origen).c_str(), rutaPrueba(destino).c_str());
  }
};
extern ArchivosPrueba FSPrueba;
// Selecciona la carpeta mas antigua o mas reciente. Raiz = prueba de firmware previo.
// Devuelve false en caso de error; hay=false significa cola vacia.
bool colaSeleccionar(bool reciente, bool& hay);
bool colaCrearPrueba();
bool colaLiberarCarpeta(); // solo elimina una carpeta vacia
void colaSeleccionarRaiz();
uint32_t colaCantidad();
// Visita pruebas en orden cronologico, restaurando la seleccion previa.
bool colaRecorrer(bool (*visitar)());
size_t colaEspacioLibre();
// Estado de la sesion, global (no pertenece a una prueba).
bool colaGuardarModo(uint8_t modo); // 0 = detenido explicitamente
uint8_t colaLeerModo();
bool colaTieneModo();
bool colaGuardarFueraCobertura(bool fuera);
bool colaFueraCobertura();
