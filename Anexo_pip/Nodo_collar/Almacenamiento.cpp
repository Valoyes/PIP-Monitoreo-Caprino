
#include "Almacenamiento.h"

#include <LittleFS.h>
#include "ColaPruebas.h"
#include <math.h>
#include <stdlib.h>
#include <string.h>

#include "Config.h"
#include "GPS.h"
#include "Caracteristicas.h"

extern uint32_t tiempoRegistroMs();

static const char* ARCHIVO_VENTANAS = "/ventanas.csv";
static const char* ARCHIVO_GPS = "/gps.csv";
static const char* ARCHIVO_EVENTOS = "/eventos.csv";
static const char* ARCHIVO_INICIO_UTC = "/inicio_utc.txt";
static const char* ARCHIVOS_BLOQUES_UTC[3] = {
  "/bloque_1_utc.txt", "/bloque_2_utc.txt", "/bloque_3_utc.txt"
};

static bool almacenamientoListo = false;
static const char* TEMP_COMPACTO = "/ventanas.compact.tmp";
static const char* CABECERA_COMPACTA = "TIEMPO_MS,NUM_VENTANA,INTERVALO_MS,CLASE_ID,CLASE_NOMBRE,TIEMPO_CARACTERISTICAS_MS,TIEMPO_MODELO_MS,TIEMPO_TOTAL_MS,LATITUD,LONGITUD,SATELITES,HDOP,UNIX_UTC_INICIO";


// ============================================================
// FUNCIONES AUXILIARES CSV
// ============================================================

static bool obtenerCampoCSV(
  const String& linea,
  uint8_t indice,
  String& resultado
) {
  uint8_t campo = 0;
  int inicio = 0;

  for (size_t i = 0; i <= linea.length(); i++) {
    if (i == linea.length() || linea[i] == ',') {
      if (campo == indice) {
        resultado = linea.substring(inicio, i);
        resultado.trim();
        return true;
      }

      campo++;
      inicio = i + 1;
    }
  }

  return false;
}

static bool obtenerEnteroCSV(
  const String& linea,
  uint8_t indice,
  uint32_t& valor
) {
  String campo;

  if (!obtenerCampoCSV(linea, indice, campo)) {
    return false;
  }

  if (campo.isEmpty()) {
    return false;
  }

  for (size_t i = 0; i < campo.length(); i++) {
    if (!isDigit(campo[i])) {
      return false;
    }
  }

  valor = strtoul(campo.c_str(), nullptr, 10);
  return true;
}

static uint8_t contarColumnas(const String& linea) {
  if (linea.isEmpty()) {
    return 0;
  }

  uint8_t cantidad = 1;

  for (size_t i = 0; i < linea.length(); i++) {
    if (linea[i] == ',') {
      cantidad++;
    }
  }

  return cantidad;
}

// Solo acepta lineas terminadas en salto de linea.
static bool leerLineaCompleta(
  File& archivo,
  String& linea
) {
  linea = "";

  while (archivo.available()) {
    char c = (char)archivo.read();

    if (c == '\n') {
      linea.trim();
      return true;
    }

    if (c != '\r') {
      linea += c;
    }
  }

  return false;
}

// ============================================================
// COMPACTACION POR PRESION DE MEMORIA (solo pruebas finalizadas)
// ============================================================

bool ventanasCompactadas() {
  File f=FSPrueba.open(ARCHIVO_VENTANAS,FILE_READ);
  if (!f) return false;
  String linea;
  bool ok=leerLineaCompleta(f,linea) && linea==CABECERA_COMPACTA;
  f.close();
  return ok;
}

static bool proyectarVentana(const String& origen, uint16_t numero, String& destino) {
  const uint8_t columnas=contarColumnas(origen);
  if (columnas!=12+NUM_CARACTERISTICAS && columnas!=13+NUM_CARACTERISTICAS) return false;
  uint32_t n=0,clase=0,utc=0;
  if (!obtenerEnteroCSV(origen,1,n) || n!=numero ||
      !obtenerEnteroCSV(origen,3,clase) || clase>5) return false;
  if (columnas==13+NUM_CARACTERISTICAS && !obtenerEnteroCSV(origen,12+NUM_CARACTERISTICAS,utc)) return false;
  // Primeras 12 columnas intactas, incluida la clase y datos de diagnostico.
  size_t fin=0; uint8_t comas=0;
  for (;fin<origen.length();++fin) if (origen[fin]==',' && ++comas==12) break;
  if (comas!=12) return false;
  destino=origen.substring(0,fin)+","+String((unsigned long)utc);
  return true;
}

bool compactarVentanasFinalizadas(uint16_t esperadas) {
  if (esperadas<MIN_VENTANAS_RECUPERACION || esperadas>TOTAL_VENTANAS_CICLO) return false;
  if (ventanasCompactadas()) return contarVentanasGuardadas()==esperadas;
  // No tocar pruebas con recuperaciones pendientes de la version previa.
  if (FSPrueba.exists("/ventanas.csv.bak") || FSPrueba.exists("/ventanas.csv.tmp")) return false;
  File origen=FSPrueba.open(ARCHIVO_VENTANAS,FILE_READ);
  if (!origen) return false;
  String linea,proyectada;
  bool ok=leerLineaCompleta(origen,linea) && linea.startsWith("TIEMPO_MS,") &&
    (contarColumnas(linea)==12+NUM_CARACTERISTICAS || contarColumnas(linea)==13+NUM_CARACTERISTICAS);
  if (!ok) { origen.close(); return false; }
  // Un temporal interrumpido es descartable: el original sigue intacto hasta rename.
  if (FSPrueba.exists(TEMP_COMPACTO) && !FSPrueba.remove(TEMP_COMPACTO)) { origen.close(); return false; }
  File destino=FSPrueba.open(TEMP_COMPACTO,FILE_WRITE);
  if (!destino) { origen.close(); return false; }
  ok=destino.println(CABECERA_COMPACTA)==strlen(CABECERA_COMPACTA)+2;
  uint16_t n=0;
  while (ok && origen.available()) {
    ok=leerLineaCompleta(origen,linea) && n<esperadas && proyectarVentana(linea,++n,proyectada);
    if (ok) ok=destino.println(proyectada)==proyectada.length()+2;
  }
  destino.flush(); destino.close(); origen.close();
  ok=ok && n==esperadas;
  // Comparacion completa, no solo longitud: verificar cada clase, UTC y metadato.
  if (ok) {
    origen=FSPrueba.open(ARCHIVO_VENTANAS,FILE_READ);
    destino=FSPrueba.open(TEMP_COMPACTO,FILE_READ);
    String copia;
    ok=origen && destino && leerLineaCompleta(origen,linea) &&
       leerLineaCompleta(destino,copia) && copia==CABECERA_COMPACTA;
    for (uint16_t i=1;ok && i<=esperadas;++i) {
      ok=leerLineaCompleta(origen,linea) && proyectarVentana(linea,i,proyectada) &&
         leerLineaCompleta(destino,copia) && copia==proyectada;
    }
    ok=ok && !origen.available() && !destino.available();
    origen.close(); destino.close();
  }
  // LittleFS rename atomico reemplaza el original solo tras verificar la copia.
  if (ok) ok=FSPrueba.rename(TEMP_COMPACTO,ARCHIVO_VENTANAS);
  if (!ok) {
    if (FSPrueba.exists(TEMP_COMPACTO)) FSPrueba.remove(TEMP_COMPACTO);
    return false;
  }
  return ventanasCompactadas() && contarVentanasGuardadas()==esperadas;
}

// ============================================================
// RECUPERACION SEGURA DE ARCHIVOS
// ============================================================

// Repara exclusivamente una ultima linea sin '\n'.
// Nunca elimina el original antes de disponer de
// una copia completa y verificada.
//
// Durante el reemplazo utiliza:
//   archivo.csv.tmp
//   archivo.csv.bak
//
// Si encuentra una situacion ambigua, se detiene
// para proteger los datos existentes.

static bool repararFinalArchivo(const char* ruta) {
  String temporal = String(ruta) + ".tmp";
  String respaldo = String(ruta) + ".bak";

  // Recuperacion de un reemplazo interrumpido.
  if (!FSPrueba.exists(ruta) &&
      FSPrueba.exists(respaldo)) {

    Serial.printf(
      "Restaurando respaldo: %s\n",
      ruta
    );

    if (!FSPrueba.rename(
      respaldo.c_str(),
      ruta
    )) {
      return false;
    }
  }

  if (!FSPrueba.exists(ruta)) {
    // Si no existe el original pero queda un
    // temporal, no se puede asumir que sea valido.
    return !FSPrueba.exists(temporal);
  }

  File origen = FSPrueba.open(ruta, FILE_READ);

  if (!origen) {
    return false;
  }

  size_t longitud = origen.size();

  if (longitud == 0) {
    origen.close();
    return true;
  }

  size_t ultimoFin = 0;

  while (origen.available()) {
    if (origen.read() == '\n') {
      ultimoFin = origen.position();
    }
  }

  origen.close();

  if (ultimoFin == longitud) {
    // Archivo completo. Un temporal viejo
    // no se utiliza ni se considera confirmado.
    return true;
  }

  Serial.printf(
    "Final incompleto detectado: %s\n",
    ruta
  );

  if (ultimoFin == 0) {
    Serial.println(
      "ERROR: no hay registros completos."
    );
    return false;
  }

  // No sobrescribir una copia de seguridad
  // anterior que podria contener datos utiles.
  if (FSPrueba.exists(respaldo)) {
    Serial.println(
      "ERROR: existe respaldo previo."
    );
    return false;
  }

  // Un temporal anterior puede corresponder
  // a una reparacion interrumpida.
  // No se elimina automaticamente.
  if (FSPrueba.exists(temporal)) {
    Serial.println(
      "ERROR: existe temporal previo."
    );
    return false;
  }

  origen = FSPrueba.open(ruta, FILE_READ);

  File destino = FSPrueba.open(
    temporal.c_str(),
    FILE_WRITE
  );

  if (!origen || !destino) {
    if (origen) origen.close();
    if (destino) destino.close();
    return false;
  }

  size_t copiados = 0;
  bool copiaCorrecta = true;

  while (copiados < ultimoFin) {
    uint8_t buffer[128];

    size_t cantidad = ultimoFin - copiados;

    if (cantidad > sizeof(buffer)) {
      cantidad = sizeof(buffer);
    }

    size_t leidos = origen.read(
      buffer,
      cantidad
    );

    if (leidos != cantidad ||
        destino.write(buffer, leidos) != leidos) {
      copiaCorrecta = false;
      break;
    }

    copiados += leidos;
  }

  destino.flush();
  origen.close();
  destino.close();

  if (!copiaCorrecta) {
    Serial.println(
      "ERROR copiando archivo."
    );
    return false;
  }

  // Verificar longitud del temporal.
  File verificacion = FSPrueba.open(
    temporal.c_str(),
    FILE_READ
  );

  if (!verificacion) {
    return false;
  }

  bool longitudCorrecta =
    verificacion.size() == ultimoFin;

  verificacion.close();

  if (!longitudCorrecta) {
    Serial.println(
      "ERROR verificando temporal."
    );
    return false;
  }

  // Primero conservar el original como respaldo.
  if (!FSPrueba.rename(
    ruta,
    respaldo.c_str()
  )) {
    Serial.println(
      "ERROR creando respaldo."
    );
    return false;
  }

  // Luego instalar la copia reparada.
  if (!FSPrueba.rename(
    temporal.c_str(),
    ruta
  )) {
    Serial.println(
      "ERROR instalando reparacion."
    );

    // Intentar devolver el original.
    if (!FSPrueba.rename(
      respaldo.c_str(),
      ruta
    )) {
      Serial.println(
        "ATENCION: original en archivo .bak"
      );
    }

    return false;
  }

  // Se conserva el respaldo deliberadamente.
  // No se elimina ningun registro original.
  Serial.printf(
    "Archivo reparado: %s\n",
    ruta
  );

  Serial.printf(
    "Respaldo conservado: %s\n",
    respaldo.c_str()
  );

  return true;
}

// ============================================================
// INICIALIZACION
// ============================================================

bool iniciarAlmacenamiento() {
  almacenamientoListo = false;

  // false: nunca formatear automaticamente.
  if (!LittleFS.begin(false)) {
    Serial.println(
      "ERROR: no se pudo iniciar LittleFS."
    );
    return false;
  }

  Serial.println(
    "LittleFS iniciado correctamente."
  );

  return revisarAlmacenamientoPrueba();
}

bool revisarAlmacenamientoPrueba() {
  almacenamientoListo = false;
  if (!repararFinalArchivo(ARCHIVO_VENTANAS) ||
      !repararFinalArchivo(ARCHIVO_GPS) ||
      !repararFinalArchivo(ARCHIVO_EVENTOS)) {

    Serial.println(
      "ERROR: recuperacion de archivos."
    );

    Serial.println(
      "Se bloquea la escritura para proteger datos."
    );

    return false;
  }

  almacenamientoListo = true;
  return true;
}

// ============================================================
// EXISTENCIA DE PRUEBA
// ============================================================

bool existePruebaGuardada() {
  return
    FSPrueba.exists(ARCHIVO_VENTANAS) ||
    FSPrueba.exists(ARCHIVO_GPS) ||
    FSPrueba.exists(ARCHIVO_EVENTOS) ||
    FSPrueba.exists(ARCHIVO_INICIO_UTC) ||
    FSPrueba.exists(ARCHIVOS_BLOQUES_UTC[0]) ||
    FSPrueba.exists(ARCHIVOS_BLOQUES_UTC[1]) ||
    FSPrueba.exists(ARCHIVOS_BLOQUES_UTC[2]) ||
    FSPrueba.exists("/ventanas.csv.bak") ||
    FSPrueba.exists("/gps.csv.bak") ||
    FSPrueba.exists("/eventos.csv.bak") ||
    FSPrueba.exists("/ventanas.csv.tmp") ||
    FSPrueba.exists("/gps.csv.tmp") ||
    FSPrueba.exists("/eventos.csv.tmp");
}

// ============================================================
// BORRAR PRUEBA
// ============================================================

bool borrarArchivoPrueba() {
  if (!almacenamientoListo) {
    return false;
  }

  // No borrar respaldos ni temporales
  // automaticamente. Requieren revision previa.
  if (
    FSPrueba.exists("/ventanas.csv.bak") ||
    FSPrueba.exists("/gps.csv.bak") ||
    FSPrueba.exists("/eventos.csv.bak") ||
    FSPrueba.exists("/ventanas.csv.tmp") ||
    FSPrueba.exists("/gps.csv.tmp") ||
    FSPrueba.exists("/eventos.csv.tmp")
  ) {
    Serial.println(
      "ERROR: existen respaldos o temporales."
    );

    Serial.println(
      "No se borran archivos automaticamente."
    );

    return false;
  }

  bool resultado = true;
  if (FSPrueba.exists(TEMP_COMPACTO) && !FSPrueba.remove(TEMP_COMPACTO)) return false;

  if (FSPrueba.exists(ARCHIVO_VENTANAS)) {
    resultado &=
      FSPrueba.remove(ARCHIVO_VENTANAS);
  }

  if (FSPrueba.exists(ARCHIVO_GPS)) {
    resultado &=
      FSPrueba.remove(ARCHIVO_GPS);
  }

  if (FSPrueba.exists(ARCHIVO_EVENTOS)) {
    resultado &=
      FSPrueba.remove(ARCHIVO_EVENTOS);
  }

  if (FSPrueba.exists(ARCHIVO_INICIO_UTC)) {
    resultado &=
      FSPrueba.remove(ARCHIVO_INICIO_UTC);
  }

  for (uint8_t b = 0; b < 3; ++b) {
    if (FSPrueba.exists(ARCHIVOS_BLOQUES_UTC[b])) {
      resultado &= FSPrueba.remove(ARCHIVOS_BLOQUES_UTC[b]);
    }
  }

  return resultado;
}

// ============================================================
// CREAR ARCHIVOS
// ============================================================

bool crearArchivoPrueba() {
  if (!almacenamientoListo ||
      existePruebaGuardada()) {

    Serial.println(
      "ERROR: ya existe una prueba o "
      "el almacenamiento no esta listo."
    );

    return false;
  }

  File ventanas = FSPrueba.open(
    ARCHIVO_VENTANAS,
    FILE_WRITE
  );

  if (!ventanas) {
    return false;
  }

  ventanas.print(
    "TIEMPO_MS,"
    "NUM_VENTANA,"
    "INTERVALO_MS,"
    "CLASE_ID,"
    "CLASE_NOMBRE,"
    "TIEMPO_CARACTERISTICAS_MS,"
    "TIEMPO_MODELO_MS,"
    "TIEMPO_TOTAL_MS,"
    "LATITUD,"
    "LONGITUD,"
    "SATELITES,"
    "HDOP"
  );

  for (uint8_t i = 0;
       i < NUM_CARACTERISTICAS;
       i++) {
    ventanas.print(",");
    ventanas.print(nombreCaracteristica(i));
  }

  // Hora real del primer muestreo de cada ventana, tomada del reloj TTGO.
  ventanas.println(",UNIX_UTC_INICIO");
  ventanas.flush();
  ventanas.close();

  File gps = FSPrueba.open(
    ARCHIVO_GPS,
    FILE_WRITE
  );

  if (!gps) {
    return false;
  }

  gps.println(
    "TIEMPO_MS,"
    "TIPO,"
    "BLOQUE,"
    "MUESTRA,"
    "SATELITES,"
    "HDOP,"
    "LATITUD,"
    "LONGITUD,"
    "CRITERIO,"
    "UNIX_UTC"
  );

  gps.flush();
  gps.close();

  File eventos = FSPrueba.open(
    ARCHIVO_EVENTOS,
    FILE_WRITE
  );

  if (!eventos) {
    return false;
  }

  eventos.println(
    "TIEMPO_MS,EVENTO,DETALLE"
  );

  eventos.flush();
  eventos.close();

  Serial.println(
    "Archivos CSV creados."
  );

  return true;
}

// ============================================================
// CONTAR VENTANAS
// ============================================================

uint16_t contarVentanasGuardadas() {
  if (!FSPrueba.exists(ARCHIVO_VENTANAS)) {
    return 0;
  }

  File archivo = FSPrueba.open(
    ARCHIVO_VENTANAS,
    FILE_READ
  );

  if (!archivo) {
    return 0;
  }

  String linea;
  uint16_t ultimaVentana = 0;
  bool compacta=false;

  while (leerLineaCompleta(archivo, linea)) {
    if (linea.startsWith("TIEMPO_MS")) {
      compacta=(linea==CABECERA_COMPACTA);
      continue;
    }

    const uint8_t columnas = contarColumnas(linea);
    // Compatible con CSV antiguos sin columna UTC.
    if (compacta ? columnas != 13 :
        (columnas != 12 + NUM_CARACTERISTICAS && columnas != 13 + NUM_CARACTERISTICAS)) {
      continue;
    }

    uint32_t numero = 0;

    if (!obtenerEnteroCSV(
      linea,
      1,
      numero
    )) {
      continue;
    }

    if (numero ==
        (uint32_t)ultimaVentana + 1) {
      ultimaVentana++;
    }
  }

  archivo.close();
  return ultimaVentana;
}

bool ventanaYaGuardada(
  uint16_t numeroVentana
) {
  return numeroVentana > 0 &&
         numeroVentana <=
           contarVentanasGuardadas();
}

// ============================================================
// CONTAR POSICIONES GPS
// ============================================================

uint8_t contarPosicionesGPSBloque(
  uint8_t bloque
) {
  if (bloque < 1 ||
      bloque > 3 ||
      !FSPrueba.exists(ARCHIVO_GPS)) {
    return 0;
  }

  File archivo = FSPrueba.open(
    ARCHIVO_GPS,
    FILE_READ
  );

  if (!archivo) {
    return 0;
  }

  bool encontradas[3] = {
    false, false, false
  };

  String linea;

  while (leerLineaCompleta(archivo, linea)) {
    if (contarColumnas(linea) != 9 && contarColumnas(linea) != 10) {
      continue;
    }

    String tipo;
    uint32_t b = 0;
    uint32_t m = 0;

    if (
      !obtenerCampoCSV(linea, 1, tipo) ||
      tipo != "POSICION" ||
      !obtenerEnteroCSV(linea, 2, b) ||
      !obtenerEnteroCSV(linea, 3, m)
    ) {
      continue;
    }

    if (b == bloque &&
        m >= 1 &&
        m <= 3) {
      encontradas[m - 1] = true;
    }
  }

  archivo.close();

  uint8_t cantidad = 0;

  for (uint8_t i = 0; i < 3; i++) {
    if (encontradas[i]) {
      cantidad++;
    }
  }

  return cantidad;
}

uint8_t contarPosicionesGPSGuardadas() {
  uint8_t total = 0;

  for (uint8_t bloque = 1;
       bloque <= 3;
       bloque++) {
    total += contarPosicionesGPSBloque(bloque);
  }

  return total;
}

bool posicionGPSYaGuardada(
  uint8_t bloque,
  uint8_t muestra
) {
  if (
    bloque < 1 || bloque > 3 ||
    muestra < 1 || muestra > 3
  ) {
    return false;
  }

  File archivo = FSPrueba.open(
    ARCHIVO_GPS,
    FILE_READ
  );

  if (!archivo) {
    return false;
  }

  String linea;
  bool encontrada = false;

  while (leerLineaCompleta(archivo, linea)) {
    if (contarColumnas(linea) != 9 && contarColumnas(linea) != 10) {
      continue;
    }

    String tipo;
    uint32_t b = 0;
    uint32_t m = 0;

    if (
      !obtenerCampoCSV(linea, 1, tipo) ||
      tipo != "POSICION" ||
      !obtenerEnteroCSV(linea, 2, b) ||
      !obtenerEnteroCSV(linea, 3, m)
    ) {
      continue;
    }

    if (b == bloque && m == muestra) {
      encontrada = true;
      break;
    }
  }

  archivo.close();
  return encontrada;
}

// ============================================================
// GUARDAR EVENTOS
// ============================================================

void guardarEvento(
  const String& evento,
  const String& detalle
) {
  if (!almacenamientoListo) {
    return;
  }

  File archivo = FSPrueba.open(
    ARCHIVO_EVENTOS,
    FILE_APPEND
  );

  if (!archivo) {
    Serial.println(
      "ERROR abriendo eventos.csv"
    );
    return;
  }

  archivo.print(tiempoRegistroMs());
  archivo.print(",");
  archivo.print(evento);
  archivo.print(",");
  archivo.println(detalle);

  archivo.flush();
  archivo.close();
}

// ============================================================
// GUARDAR POSICION GPS
// ============================================================

bool guardarPosicionGPS(
  uint8_t bloque,
  uint8_t muestra,
  double latitud,
  double longitud,
  uint32_t satelites,
  float hdop,
  bool degradado,
  bool validado,
  uint32_t unixUtc
) {
  if (!almacenamientoListo) {
    return false;
  }

  if (
    bloque < 1 || bloque > 3 ||
    muestra < 1 || muestra > 3
  ) {
    return false;
  }

  if (
    !isfinite(latitud) ||
    !isfinite(longitud) ||
    !isfinite(hdop) ||
    latitud < -90.0 ||
    latitud > 90.0 ||
    longitud < -180.0 ||
    longitud > 180.0 ||
    hdop < 0.0f ||
    hdop >= (degradado ? 3.5f : 3.0f)
  ) {
    return false;
  }

  if (posicionGPSYaGuardada(
    bloque,
    muestra
  )) {
    return true;
  }

  File archivo = FSPrueba.open(
    ARCHIVO_GPS,
    FILE_APPEND
  );

  if (!archivo) {
    return false;
  }

  archivo.print(tiempoRegistroMs());
  archivo.print(",POSICION,");
  archivo.print(bloque);
  archivo.print(",");
  archivo.print(muestra);
  archivo.print(",");
  archivo.print(satelites);
  archivo.print(",");
  archivo.print(hdop, 2);
  archivo.print(",");
  archivo.print(latitud, 6);
  archivo.print(",");
  archivo.print(longitud, 6);
  archivo.print(",");
  archivo.print(
    !validado ? "DUDOSO" : (degradado ? "DEGRADADO" : "NORMAL")
  );
  archivo.print(",");
  archivo.println(unixUtc);

  archivo.flush();
  archivo.close();

  return posicionGPSYaGuardada(
    bloque,
    muestra
  );
}

// ============================================================
// DIAGNOSTICO GPS
// ============================================================

void guardarDiagnosticoGPS() {
  if (!almacenamientoListo) {
    return;
  }

  File archivo = FSPrueba.open(
    ARCHIVO_GPS,
    FILE_APPEND
  );

  if (!archivo) {
    return;
  }

  archivo.print(tiempoRegistroMs());
  archivo.print(",DIAGNOSTICO,0,0,");
  archivo.print(obtenerSatelites());
  archivo.print(",");
  archivo.print(obtenerHDOP(), 2);
  archivo.print(",");

  if (posicionGPSValida()) {
    archivo.print(obtenerLatitud(), 6);
    archivo.print(",");
    archivo.print(obtenerLongitud(), 6);
  } else {
    archivo.print("NA,NA");
  }

  archivo.print(",");
  archivo.print(
    criterioDegradado
      ? "DEGRADADO"
      : "NORMAL"
  );
  archivo.println(",0");

  archivo.flush();
  archivo.close();
}

// ============================================================
// NOMBRE DE CLASE
// ============================================================

static const char* obtenerNombreClase(
  uint8_t clase
) {
  switch (clase) {
    case QUIETO:
      return "Quieto";

    case ALIMENTANDOSE:
      return "Alimentandose";

    case CAMINANDO:
      return "Caminando";

    case MOVIMIENTO_RAPIDO:
      return "MovimientoRapido";

    case NO_IDENTIFICADO:
      return "NoIdentificado";

    case CONDICION_CONFUSA:
      return "CondicionConfusa";

    default:
      return "Desconocida";
  }
}

// ============================================================
// GUARDAR VENTANA IMU
// ============================================================

bool guardarVentana(
  uint32_t numeroVentana,
  uint32_t intervalo,
  uint8_t clase,
  uint32_t tiempoCaracteristicas,
  uint32_t tiempoModelo,
  uint32_t tiempoTotal,
  uint32_t inicioVentanaUtc
) {
  if (!almacenamientoListo) {
    return false;
  }

  if (
    numeroVentana == 0 ||
    numeroVentana > 150
  ) {
    return false;
  }

  if (ventanaYaGuardada(
    (uint16_t)numeroVentana
  )) {
    return true;
  }

  if (
    numeroVentana !=
    (uint32_t)contarVentanasGuardadas() + 1
  ) {
    Serial.println(
      "ERROR: secuencia de ventanas invalida."
    );
    return false;
  }

  File archivo = FSPrueba.open(
    ARCHIVO_VENTANAS,
    FILE_APPEND
  );

  if (!archivo) {
    return false;
  }

  archivo.print(tiempoRegistroMs());
  archivo.print(",");
  archivo.print(numeroVentana);
  archivo.print(",");
  archivo.print(intervalo);
  archivo.print(",");
  archivo.print(clase);
  archivo.print(",");
  archivo.print(obtenerNombreClase(clase));
  archivo.print(",");
  archivo.print(tiempoCaracteristicas);
  archivo.print(",");
  archivo.print(tiempoModelo);
  archivo.print(",");
  archivo.print(tiempoTotal);
  archivo.print(",");

  if (posicionGPSValida()) {
    archivo.print(obtenerLatitud(), 6);
    archivo.print(",");
    archivo.print(obtenerLongitud(), 6);
  } else {
    archivo.print("NA,NA");
  }

  archivo.print(",");
  archivo.print(obtenerSatelites());
  archivo.print(",");
  archivo.print(obtenerHDOP(), 2);

  for (uint8_t i = 0;
       i < NUM_CARACTERISTICAS;
       i++) {

    archivo.print(",");
    archivo.print(caracteristicas[i], 6);
  }

  archivo.print(",");
  archivo.println(inicioVentanaUtc);
  archivo.flush();
  archivo.close();

  return ventanaYaGuardada(
    (uint16_t)numeroVentana
  );
}

// ============================================================
// FECHA/HORA REAL DE INICIO DE PRUEBA (UTC)
// ============================================================

bool prepararInicioPruebaUtc() {
  if (!almacenamientoListo) return false;
  File f = FSPrueba.open(ARCHIVO_INICIO_UTC, FILE_WRITE);
  if (!f) return false;
  size_t escritos = f.println("0");
  f.flush();
  f.close();
  return escritos > 0;
}

uint32_t leerInicioPruebaUtc() {
  File f = FSPrueba.open(ARCHIVO_INICIO_UTC, FILE_READ);
  if (!f) return 0;
  uint32_t instante = (uint32_t)f.parseInt();
  f.close();
  return instante >= 1577836800UL ? instante : 0;
}

bool guardarInicioPruebaUtc(uint32_t instante) {
  if (!almacenamientoListo || instante < 1577836800UL) return false;
  uint32_t anterior = leerInicioPruebaUtc();
  if (anterior != 0) return anterior == instante;

  File f = FSPrueba.open(ARCHIVO_INICIO_UTC, FILE_WRITE);
  if (!f) return false;
  size_t escritos = f.println(instante);
  f.flush();
  f.close();
  return escritos > 0 && leerInicioPruebaUtc() == instante;
}

// ============================================================
// HORA DE INICIO DE CADA BLOQUE IMU
// ============================================================

uint32_t leerInicioBloqueImuUtc(uint8_t bloque) {
  if (bloque < 1 || bloque > 3) return 0;
  File f = FSPrueba.open(ARCHIVOS_BLOQUES_UTC[bloque - 1], FILE_READ);
  if (!f) return 0;
  const uint32_t valor = (uint32_t)f.parseInt();
  f.close();
  return valor >= 1577836800UL ? valor : 0;
}

bool guardarInicioBloqueImuUtc(uint8_t bloque, uint32_t instante) {
  if (!almacenamientoListo || bloque < 1 || bloque > 3) return false;
  if (instante != 0 && instante < 1577836800UL) return false;
  const char* ruta = ARCHIVOS_BLOQUES_UTC[bloque - 1];
  if (FSPrueba.exists(ruta)) return leerInicioBloqueImuUtc(bloque) == instante;
  File f = FSPrueba.open(ruta, FILE_WRITE);
  if (!f) return false;
  const size_t escritos = f.println(instante);
  f.flush();
  f.close();
  return escritos > 0 && leerInicioBloqueImuUtc(bloque) == instante;
}

// ============================================================
// MOSTRAR ARCHIVOS
// ============================================================

static void mostrarCSV(
  const char* ruta,
  const char* nombre
) {
  Serial.println();
  Serial.println("================================");
  Serial.println(nombre);
  Serial.println("================================");

  if (!FSPrueba.exists(ruta)) {
    Serial.println("Archivo no encontrado.");
    return;
  }

  File archivo = FSPrueba.open(
    ruta,
    FILE_READ
  );

  if (!archivo) {
    return;
  }

  while (archivo.available()) {
    Serial.write(archivo.read());
  }

  archivo.close();

  Serial.println();
  Serial.println("FIN DEL ARCHIVO");
}

void mostrarArchivoGuardado() {
  if (!existePruebaGuardada()) {
    Serial.println(
      "No existen pruebas guardadas."
    );
    return;
  }

  mostrarCSV(
    ARCHIVO_VENTANAS,
    "VENTANAS.CSV"
  );

  mostrarCSV(
    ARCHIVO_GPS,
    "GPS.CSV"
  );

  mostrarCSV(
    ARCHIVO_EVENTOS,
    "EVENTOS.CSV"
  );

  Serial.println();
  Serial.println("================================");
  Serial.println(" FIN DE DESCARGA CSV");
  Serial.println("================================");
}
