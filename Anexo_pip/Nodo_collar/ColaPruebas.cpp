#include "ColaPruebas.h"
#include <stdlib.h>
#include <string.h>
#include <stdio.h>

ArchivosPrueba FSPrueba;
static const char* BASE = "/cola_pip";
static String prefijo;

String rutaPrueba(const char* ruta) { return prefijo + ruta; }
void colaSeleccionarRaiz() { prefijo = ""; }
size_t colaEspacioLibre() {
  size_t total = LittleFS.totalBytes(), usados = LittleFS.usedBytes();
  return total > usados ? total - usados : 0;
}
static bool hayPruebaRaiz() {
  const char* const archivos[] = {
    "/control_prueba.txt", "/prueba_id.txt", "/fase_tx.txt", "/fase_tx.txt.tmp",
    "/control_prueba.txt.tmp", "/prueba_id.txt.tmp", "/ventanas.csv", "/gps.csv", "/eventos.csv",
    "/inicio_utc.txt", "/bloque_1_utc.txt", "/bloque_2_utc.txt", "/bloque_3_utc.txt",
    "/ventanas.csv.bak", "/gps.csv.bak", "/eventos.csv.bak",
    "/ventanas.csv.tmp", "/gps.csv.tmp", "/eventos.csv.tmp", "/bat_lora_prueba.csv"
  };
  for (const char* p : archivos) if (LittleFS.exists(p)) return true;
  return false;
}
struct Inventario { uint32_t menor=0, mayor=0, maxNumero=0, cantidad=0; };
static bool inventario(Inventario& r, uint32_t despues=0) {
  if (!LittleFS.exists(BASE) && !LittleFS.mkdir(BASE)) return false;
  File dir = LittleFS.open(BASE, "r");
  if (!dir || !dir.isDirectory()) return false;
  for (File f = dir.openNextFile(); f; f = dir.openNextFile()) {
    const char* nombre = f.name();
    const char* barra = strrchr(nombre, '/');
    if (barra) nombre = barra+1;
    char* fin=nullptr;
    unsigned long valor = strtoul(nombre, &fin, 10);
    if (!f.isDirectory() || strlen(nombre)!=10 || !fin || *fin || !valor || valor>UINT32_MAX) {
      f.close(); dir.close(); return false; // no ignorar carpetas desconocidas
    }
    uint32_t numero = (uint32_t)valor;
    if (numero>r.maxNumero) r.maxNumero=numero;
    File contenido = f.openNextFile();
    const bool ocupada = (bool)contenido;
    contenido.close(); f.close();
    // Un corte entre mkdir y el primer metadato puede dejar una carpeta vacia.
    if (!ocupada) continue;
    if (numero>despues && (!r.menor || numero<r.menor)) r.menor=numero;
    if (numero>r.mayor) r.mayor=numero;
    ++r.cantidad;
  }
  dir.close();
  return true;
}
static String carpeta(uint32_t numero) {
  char ruta[40]; snprintf(ruta,sizeof(ruta),"%s/%010lu",BASE,(unsigned long)numero);
  return String(ruta);
}
bool colaSeleccionar(bool reciente, bool& hay) {
  Inventario r;
  if (!inventario(r)) return false;
  const bool raiz = hayPruebaRaiz();
  hay = raiz || r.cantidad;
  if (r.cantidad && (reciente || !raiz)) prefijo=carpeta(reciente?r.mayor:r.menor);
  else colaSeleccionarRaiz();
  return true;
}
bool colaRecorrer(bool (*visitar)()) {
  const String anterior=prefijo;
  bool ok=true;
  if (hayPruebaRaiz()) { colaSeleccionarRaiz(); ok=visitar(); }
  uint32_t ultimo=0;
  while (ok) {
    Inventario r;
    if (!inventario(r,ultimo)) { ok=false; break; }
    if (!r.menor) break;
    ultimo=r.menor;
    prefijo=carpeta(ultimo);
    ok=visitar();
  }
  prefijo=anterior;
  return ok;
}
bool colaCrearPrueba() {
  Inventario r;
  if (!inventario(r) || r.maxNumero==UINT32_MAX) return false;
  String nueva=carpeta(r.maxNumero+1);
  if (!LittleFS.mkdir(nueva.c_str())) return false;
  prefijo=nueva;
  return true;
}
bool colaLiberarCarpeta() {
  if (!prefijo.length()) return true;
  if (!LittleFS.rmdir(prefijo.c_str())) return false;
  colaSeleccionarRaiz();
  return true;
}
uint32_t colaCantidad() {
  Inventario r;
  if (!inventario(r)) return UINT32_MAX;
  return r.cantidad + (hayPruebaRaiz()?1:0);
}

static bool guardarGlobal(const char* ruta, uint8_t valor) {
  String tmp=String(ruta)+".tmp";
  File f=LittleFS.open(tmp.c_str(),"w");
  if(!f) return false;
  bool ok=f.println(valor)>0; f.flush(); f.close();
  return ok && LittleFS.rename(tmp.c_str(),ruta);
}
static uint8_t leerGlobal(const char* ruta) {
  File f=LittleFS.open(ruta,"r");
  if(!f) return 0;
  String s=f.readStringUntil('\n'); f.close(); s.trim();
  return s=="1"?1:s=="2"?2:0;
}
bool colaGuardarModo(uint8_t modo) {return modo<=2 && guardarGlobal("/pip_continuo.txt",modo);}
uint8_t colaLeerModo() {return leerGlobal("/pip_continuo.txt");}
bool colaTieneModo() {return LittleFS.exists("/pip_continuo.txt");}
bool colaGuardarFueraCobertura(bool fuera) {return guardarGlobal("/pip_sin_enlace.txt",fuera?1:0);}
bool colaFueraCobertura() {return leerGlobal("/pip_sin_enlace.txt")==1;}
