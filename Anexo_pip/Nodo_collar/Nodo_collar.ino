
#include <Arduino.h>
#include <LittleFS.h>
#include "ColaPruebas.h"
#include <string.h>
#include <esp_sleep.h>

#include "Config.h"
#include "GPS.h"
#include "IMU.h"
#include "Caracteristicas.h"
#include "ModeloArboles.h"
#include "Almacenamiento.h"
#include "ModosTrabajo.h"
#include "RadioPIP.h"
#include "Bateria.h"
#include "EstadisticasLoRa.h"
#include <stdlib.h>


// ============================================================
// SISTEMA DE MONITOREO CAPRINO
// TTGO T-BEAM V1.2
// ============================================================

static const uint8_t TOTAL_BLOQUES = 3;
static const uint16_t VENTANAS_BLOQUE = 50;
static const uint16_t VENTANAS_TOTAL = 150;
static const uint32_t DESCANSO_MS = 150000UL;
// RTC conserva SOLO la continuidad del Deep Sleep programado.
RTC_DATA_ATTR static uint32_t rtcMarca = 0;
RTC_DATA_ATTR static uint8_t rtcBloqueSiguiente = 0;
RTC_DATA_ATTR static uint8_t rtcModo = 1;
RTC_DATA_ATTR static uint32_t rtcPruebaId = 0;
static const uint32_t MARCA_SLEEP = 0x50495037UL;

enum EstadoSistema {
  ESPERANDO_ORDEN,
  ADQUIRIENDO_GPS,
  ADQUIRIENDO_IMU,
  DESCANSANDO,
  PRUEBA_COMPLETA,
  TRANSMITIENDO_LORA,
  ERROR_SISTEMA
};

static EstadoSistema estado = ESPERANDO_ORDEN;
static uint8_t modoSeleccionado = 0; // Sin modo seleccionado inicialmente.
static bool esperandoModo = false;
static bool pruebaIncompleta = false;
static const char* CONTROL_PRUEBA = "/control_prueba.txt";
static const char* ARCHIVO_ID = "/prueba_id.txt";
static uint32_t pruebaIdActual = 0;
// Persisten entre reinicios y cargas de firmware (sin borrar LittleFS).
static const char* ARCHIVO_FASE_TX="/fase_tx.txt";
static const char* ARCHIVO_ORDEN="/ultima_orden.txt";
static const char* ARCHIVO_STOP_LOCAL="/stop_local.txt";
static bool guardarNumero(const char* ruta,uint32_t valor) {
  File f=LittleFS.open(ruta,"w");
  if(!f)return false;
  f.println(valor);f.flush();f.close();return true;
}
static uint32_t leerNumero(const char* ruta) {
  File f=LittleFS.open(ruta,"r");
  if(!f)return 0;
  uint32_t v=(uint32_t)f.parseInt();f.close();return v;
}
static String leerFaseTx() {
  File f=FSPrueba.open(ARCHIVO_FASE_TX,"r");
  if(!f)return "PENDIENTE";
  String v=f.readStringUntil('\n');f.close();v.trim();return v;
}
static bool guardarTextoPrueba(const char* ruta, const String& texto) {
  String tmp=String(ruta)+".tmp";
  File f=FSPrueba.open(tmp.c_str(),"w");
  if(!f) return false;
  bool ok=f.println(texto)==texto.length()+2; // Arduino println agrega CRLF
  f.flush();f.close();
  return ok && FSPrueba.rename(tmp.c_str(),ruta);
}
static bool guardarFaseTx(const char* fase) {
  return guardarTextoPrueba(ARCHIVO_FASE_TX,String(fase));
}
static bool detenidoPorOrden = false;

static bool guardarIdPrueba(uint32_t id) {
  return guardarTextoPrueba(ARCHIVO_ID,String((unsigned long)id));
}
static uint32_t leerIdPrueba() {
  File f=FSPrueba.open(ARCHIVO_ID,"r");
  if (!f) return 0;
  String v=f.readStringUntil('\n');f.close();v.trim();
  char* fin=nullptr;
  unsigned long id=strtoul(v.c_str(),&fin,10);
  return fin && !*fin && id<=UINT32_MAX ? (uint32_t)id:0;
}

// Metadatos persistentes independientes de los CSV de sensores.
static bool guardarControl(const char* situacion) {
  return guardarTextoPrueba(CONTROL_PRUEBA,String(modoSeleccionado)+","+situacion);
}
static bool leerControl(uint8_t& modo, String& situacion) {
  File archivo = FSPrueba.open(CONTROL_PRUEBA, "r");
  if (!archivo) return false;
  String linea = archivo.readStringUntil('\n');
  archivo.close();
  linea.trim();
  int separador = linea.indexOf(',');
  if (separador < 0) return false;
  modo = (uint8_t)linea.substring(0, separador).toInt();
  situacion = linea.substring(separador + 1);
  return modoTrabajoValido(modo) &&
    (situacion == "CURSO" || situacion == "COMPLETA" || situacion == "INCOMPLETA");
}

static bool borrarPruebaYControl() {
  if (!borrarArchivoPrueba()) return false;
  if (!limpiarTelemetriaBateriaPrueba()) return false;
  if (FSPrueba.exists(CONTROL_PRUEBA) && !FSPrueba.remove(CONTROL_PRUEBA)) return false;
  if (FSPrueba.exists(ARCHIVO_ID) && !FSPrueba.remove(ARCHIVO_ID)) return false;
  // Estadisticas de la prueba (la cola STATS global nunca se borra aqui).
  const char* const restos[]={"/lora_stats_actual.txt","/lora_stats_actual.tmp",
    "/prueba_id.txt.tmp","/control_prueba.txt.tmp","/fase_tx.txt.tmp",ARCHIVO_STOP_LOCAL};
  for(const char* ruta:restos) if(FSPrueba.exists(ruta) && !FSPrueba.remove(ruta))return false;
  // No borrar ARCHIVO_ORDEN: evita ejecutar un START viejo tras reiniciar.
  if(FSPrueba.exists(ARCHIVO_FASE_TX) && !FSPrueba.remove(ARCHIVO_FASE_TX))return false;
  if(!colaLiberarCarpeta()) return false;
  pruebaIdActual = 0;
  pruebaIncompleta = false;
  return true;
}
static uint8_t bloqueActual = 0;
static uint16_t ventanasBloque = 0;
static uint16_t ventanasTotales = 0;
static bool ejecucionContinua = false;
static bool fueraCobertura = false;
static void ejecutarCancelacion(uint32_t id);
static void transmitirPruebaPendiente(bool incompleta);
static bool borrarColaCompleta() {
  bool hay=false;
  while(colaSeleccionar(false,hay) && hay) {
    if(!borrarPruebaYControl())return false;
  }
  return colaCantidad()==0;
}

static bool imuDisponible = false;
static bool gpsInicializado = false;
static uint32_t inicioBloqueIMU = 0;
static uint32_t ultimaVentanaMs = 0;
static uint32_t erroresIMU = 0;
static uint32_t ventanasCongeladas = 0;
static uint16_t ultimoComandoId = 0;
// ============================================================
// BUFFERS IMU
// ============================================================

static MuestraIMU bufferA[NUM_MUESTRAS];
static MuestraIMU bufferB[NUM_MUESTRAS];

static MuestraIMU* bufferEscritura = bufferA;
static MuestraIMU* bufferLectura = nullptr;
static volatile uint32_t inicioVentanaListaUtc = 0;
static uint32_t inicioBufferAUtc = 0;
static uint32_t inicioBufferBUtc = 0;

static volatile uint16_t indiceMuestra = 0;
static volatile bool ventanaLista = false;
static volatile bool tareaActiva = false;

static TaskHandle_t tareaIMU = nullptr;
static portMUX_TYPE mux = portMUX_INITIALIZER_UNLOCKED;

uint32_t tiempoRegistroMs() {
  return millis();
}

// ============================================================
// MODO
// ============================================================

static const char* nombreModoActual() {
  return nombreModoTrabajo(modoSeleccionado);
}

// ============================================================
// ESTADO
// ============================================================

static void mostrarEstado() {
  Serial.println();
  Serial.println("================================");
  Serial.println(" ESTADO DEL COLLAR");
  Serial.println("================================");

  Serial.printf("Modo: %s\n", modoTrabajoValido(modoSeleccionado) ? nombreModoActual() : "SIN SELECCIONAR");
  Serial.printf("Situacion: %s\n", pruebaIncompleta ? "INCOMPLETA - PENDIENTE DE ENVIO" :
    estado == ADQUIRIENDO_GPS ? "ADQUIRIENDO GPS" :
    estado == ADQUIRIENDO_IMU ? "ADQUIRIENDO IMU" :
    estado == DESCANSANDO ? "DESCANSO" :
    estado == TRANSMITIENDO_LORA ? "TRANSMITIENDO LORA" :
    estado == ERROR_SISTEMA ? "ERROR" : "ESPERANDO");
  Serial.printf("STOP recibido: %s\n", detenidoPorOrden ? "SI" : "NO");
  Serial.printf("ID prueba: %lu | LoRa: %s\n", (unsigned long)pruebaIdActual, radioLoRaActiva()?"ENCENDIDO":"APAGADO");
  Serial.printf("Bloque: %u/%u\n", bloqueActual, TOTAL_BLOQUES);
  Serial.printf("Ventanas RAM: %u/%u\n", ventanasTotales, VENTANAS_TOTAL);
  Serial.printf("Ventanas LittleFS: %u/%u\n",
                contarVentanasGuardadas(), VENTANAS_TOTAL);
  Serial.printf("GPS guardados: %u/3\n",
                contarPosicionesGPSGuardadas());
  Serial.printf("Errores IMU: %lu\n",
                (unsigned long)erroresIMU);
  Serial.printf("Pruebas en LittleFS: %lu | Libre: %lu bytes | Sin cobertura: %s\n",
      (unsigned long)colaCantidad(),(unsigned long)colaEspacioLibre(),fueraCobertura?"SI":"NO");
  Serial.println("================================");
}

// ============================================================
// TAREA DE MUESTREO IMU
// ============================================================

static void tareaMuestreo(void* parametro) {
  (void)parametro;

  TickType_t anterior = xTaskGetTickCount();

  while (true) {
    vTaskDelayUntil(&anterior, pdMS_TO_TICKS(10));

    if (!tareaActiva) {
      break;
    }

    MuestraIMU muestra;

    if (!leerIMU(muestra)) {
      erroresIMU++;
      continue;
    }

    // Captura la hora del primer dato de cada ventana de 300 muestras.
    if (indiceMuestra == 0) {
      if (bufferEscritura == bufferA) inicioBufferAUtc = horaUtcTTGO();
      else inicioBufferBUtc = horaUtcTTGO();
    }
    bufferEscritura[indiceMuestra++] = muestra;

    if (indiceMuestra >= NUM_MUESTRAS) {
      portENTER_CRITICAL(&mux);

      bufferLectura = bufferEscritura;
      inicioVentanaListaUtc = (bufferEscritura == bufferA)
        ? inicioBufferAUtc : inicioBufferBUtc;
      bufferEscritura =
        bufferEscritura == bufferA ? bufferB : bufferA;

      indiceMuestra = 0;
      ventanaLista = true;

      portEXIT_CRITICAL(&mux);

      while (ventanaLista && tareaActiva) {
        vTaskDelay(pdMS_TO_TICKS(1));
      }
    }
  }

  tareaIMU = nullptr;
  vTaskDelete(nullptr);
}

static void detenerMuestreoIMU() {
  tareaActiva = false;

  portENTER_CRITICAL(&mux);
  ventanaLista = false;
  portEXIT_CRITICAL(&mux);

  uint32_t inicio = millis();

  while (
    tareaIMU != nullptr &&
    millis() - inicio < 1000UL
  ) {
    delay(1);
  }

  if (tareaIMU != nullptr) {
    vTaskDelete(tareaIMU);
    tareaIMU = nullptr;
  }

  indiceMuestra = 0;
  bufferLectura = nullptr;
  inicioVentanaListaUtc = 0;
}

// ============================================================
// DECLARACIONES
// ============================================================

static void iniciarBloqueGPS();
static void iniciarBloqueIMU();
static void finalizarBloqueIMU();
static void iniciarDescanso();
static void finalizarPruebaLocal();

// ============================================================
// GPS
// ============================================================

static void iniciarBloqueGPS() {
  estado = ADQUIRIENDO_GPS;

  // comenzarAdquisicionGPS() ya inicializa la UART del GPS.
  // No llamar iniciarGPS() aqui: causaba una doble inicializacion.
  gpsInicializado = true;

  TipoInicioGPS tipo =
    bloqueActual == 1 ? GPS_INICIO_FRIO : GPS_INICIO_CALIENTE;

  comenzarAdquisicionGPS(bloqueActual, tipo);
  // Una lectura real de bateria por bloque; sin modificar el muestreo IMU.
  if (!registrarTelemetriaBateriaBloque(bloqueActual))
    Serial.println("BATERIA: no se pudo persistir la muestra LoRa del bloque");

  guardarEvento(
    "INICIO_GPS",
    String("Bloque=") + bloqueActual
  );

  Serial.println();
  Serial.printf("GPS BLOQUE %u/3\n", bloqueActual);
}

// ============================================================
// IMU
// ============================================================

static void iniciarBloqueIMU() {
  estado = ADQUIRIENDO_IMU;
  imuDisponible = iniciarIMU();
  if (!imuDisponible) {
    Serial.println("ERROR: no se pudo iniciar MPU6500");
    estado = ERROR_SISTEMA;
    return;
  }

  indiceMuestra = 0;
  bufferEscritura = bufferA;
  bufferLectura = nullptr;
  ventanaLista = false;
  inicioVentanaListaUtc = 0;
  inicioBufferAUtc = 0;
  inicioBufferBUtc = 0;

  inicioBloqueIMU = millis();
  const uint32_t inicioBloqueUtc = horaUtcTTGO();
  if (!guardarInicioBloqueImuUtc(bloqueActual, inicioBloqueUtc)) {
    guardarEvento("ERROR_HORA_IMU", String("Bloque=") + bloqueActual);
    estado = ERROR_SISTEMA;
    return;
  }
  Serial.printf("INICIO BLOQUE IMU %u UTC=%lu\n",
                bloqueActual, (unsigned long)inicioBloqueUtc);
  ultimaVentanaMs = 0;
  tareaActiva = true;

  BaseType_t resultado = xTaskCreatePinnedToCore(
    tareaMuestreo,
    "MuestreoIMU",
    4096,
    nullptr,
    2,
    &tareaIMU,
    0
  );

  if (resultado != pdPASS) {
    tareaActiva = false;
    tareaIMU = nullptr;

    guardarEvento(
      "ERROR_IMU",
      "No se pudo crear tarea"
    );

    estado = ERROR_SISTEMA;
    return;
  }

  guardarEvento(
    "INICIO_IMU",
    String("Bloque=") + bloqueActual +
    ";VentanasPrevias=" + ventanasBloque
  );

  Serial.println();
  Serial.println("================================");
  Serial.printf(" IMU BLOQUE %u/3\n", bloqueActual);
  Serial.printf(" Ventanas previas: %u/50\n", ventanasBloque);
  Serial.printf(" Siguiente ventana total: %u\n", ventanasTotales + 1);
  Serial.println(" Frecuencia: 100 Hz");
  Serial.println("================================");
}

// ============================================================
// PROCESAR VENTANA
// ============================================================

static void procesarVentana() {
  MuestraIMU* lectura = nullptr;
  uint32_t inicioUTC = 0;

  portENTER_CRITICAL(&mux);
  lectura = bufferLectura;
  inicioUTC = inicioVentanaListaUtc;
  portEXIT_CRITICAL(&mux);

  if (lectura == nullptr) {
    return;
  }

  memcpy(
    muestrasIMU,
    lectura,
    sizeof(MuestraIMU) * NUM_MUESTRAS
  );

  portENTER_CRITICAL(&mux);
  bufferLectura = nullptr;
  ventanaLista = false;
  portEXIT_CRITICAL(&mux);

  uint32_t ahora = millis();

  uint32_t intervalo =
    ultimaVentanaMs == 0 ? 0 : ahora - ultimaVentanaMs;

  ultimaVentanaMs = ahora;

  uint32_t inicio = millis();
  calcular19Caracteristicas();

  uint32_t tiempoCaracteristicas = millis() - inicio;

  bool congelada =
    caracteristicas[STD_AMAG] < 0.000001f &&
    caracteristicas[STD_GMAG] < 0.000001f;

  if (congelada) {
    ventanasCongeladas++;

    guardarEvento(
      "IMU_CONGELADA",
      String(ventanasTotales + 1)
    );
  }

  inicio = millis();

  uint8_t clase = clasificarModelo(caracteristicas);
  uint32_t tiempoModelo = millis() - inicio;

  uint16_t siguienteVentana = ventanasTotales + 1;

  bool guardado = guardarVentana(
    siguienteVentana,
    intervalo,
    clase,
    tiempoCaracteristicas,
    tiempoModelo,
    tiempoCaracteristicas + tiempoModelo,
    inicioUTC
  );

  if (!guardado) {
    Serial.printf(
      "ERROR guardando ventana %u\n",
      siguienteVentana
    );

    detenerMuestreoIMU();
    estado = ERROR_SISTEMA;
    return;
  }

  if (!ventanaYaGuardada(siguienteVentana)) {
    Serial.println("ERROR: ventana no confirmada");

    detenerMuestreoIMU();
    estado = ERROR_SISTEMA;
    return;
  }

  ventanasTotales = siguienteVentana;
  ventanasBloque++;

  Serial.printf(
    "Bloque %u/3 | Ventana %u/50 | "
    "Total %u/150 | Clase: %s\n",
    bloqueActual,
    ventanasBloque,
    ventanasTotales,
    nombreClase(clase)
  );
}

// ============================================================
// DESCANSO
// ============================================================

static void iniciarDescanso() {
  estado = DESCANSANDO;
  guardarEvento("INICIO_DEEP_SLEEP", String("Bloque=") + bloqueActual);
  rtcBloqueSiguiente = bloqueActual + 1;
  rtcModo = modoSeleccionado;
  rtcPruebaId = pruebaIdActual;
  rtcMarca = MARCA_SLEEP;
  Serial.printf("DEEP SLEEP 150 s | proximo bloque=%u\\n", rtcBloqueSiguiente);
  Serial.flush();
  esp_sleep_disable_wakeup_source(ESP_SLEEP_WAKEUP_ALL);
  if (esp_sleep_enable_timer_wakeup((uint64_t)DESCANSO_MS * 1000ULL) != ESP_OK) {
    rtcMarca = 0;
    estado = ERROR_SISTEMA;
    return;
  }
  prepararDeepSleepBateria(DESCANSO_MS);
  esp_deep_sleep_start();
  rtcMarca = 0;
  estado = ERROR_SISTEMA; // Nunca deberia regresar
}

// ============================================================
// FINALIZAR BLOQUE
// ============================================================

static void finalizarBloqueIMU() {
  detenerMuestreoIMU();

  guardarEvento(
    "FIN_IMU",
    String("Bloque=") + bloqueActual +
    ";Ventanas=" + ventanasBloque
  );

  Serial.println();
  Serial.println("================================");
  Serial.println(" BLOQUE IMU COMPLETADO");
  Serial.println("================================");

  Serial.printf("Bloque: %u/3\n", bloqueActual);
  Serial.printf("Ventanas totales: %u/150\n", ventanasTotales);

  // Los tres bloques descansan 150 s. Tras el tercero se transmite.
  iniciarDescanso();
}

// ============================================================
// NUEVO CICLO
// ============================================================

// Solo se llama con adquisicion terminada y sin enlace, al alcanzar la
// reserva original de 96 KiB. No cambia el modo solicitado en control_prueba.
static bool compactarPendientePorMemoria() {
  uint8_t modo=0; String situacion;
  if (!leerControl(modo,situacion) || situacion=="CURSO") return true;
  const String fase=leerFaseTx();
  if (fase=="CONFIRMADA" || ventanasCompactadas()) return true;
  // Usuario: el DATA es identico antes/despues, incluso si espera SAVED.
  // Investigador: END extendido permite recuperar incluso ESPERANDO_SAVED.
  if (modo==2 && !HABILITAR_DEGRADACION_INVESTIGADOR) return true;
  if (fase!="PENDIENTE" && fase!="ESPERANDO_SAVED") return true;
  const uint16_t n=contarVentanasGuardadas();
  if (situacion=="COMPLETA" && n!=VENTANAS_TOTAL) return true;
  if (n<MIN_VENTANAS_RECUPERACION || n>VENTANAS_TOTAL) return true;
  const size_t antes=colaEspacioLibre();
  if (!compactarVentanasFinalizadas(n)) {
    Serial.printf("MEMORIA: compactacion no completada id=%lu; revisar archivos.\n",(unsigned long)leerIdPrueba());
    return true; // continuar con las otras pruebas; no forzar eliminacion
  }
  Serial.printf("MEMORIA: prueba %lu compactada modo original=%u; libre %lu -> %lu bytes.\n",
    (unsigned long)leerIdPrueba(),modo,(unsigned long)antes,(unsigned long)colaEspacioLibre());
  return true;
}

static bool prepararNuevoCiclo(bool confirmarInicio = false) {
  if (!modoTrabajoValido(modoSeleccionado)) return false;
  if (!colaGuardarModo(modoSeleccionado)) return false;
  if (fueraCobertura && colaEspacioLibre() < RESERVA_NUEVA_PRUEBA_BYTES) {
    Serial.println("MEMORIA: umbral alcanzado; compactando pruebas pendientes.");
    if (!colaRecorrer(compactarPendientePorMemoria)) return false;
  }
  if (colaEspacioLibre() < RESERVA_NUEVA_PRUEBA_BYTES) {
    Serial.printf("MEMORIA: %lu bytes libres. No se borran pruebas pendientes.\n",
                  (unsigned long)colaEspacioLibre());
    if(colaCantidad()==0 || colaCantidad()==UINT32_MAX) return false;
    if(confirmarInicio) confirmarStartLoRa(leerNumero(ARCHIVO_ORDEN));
    apagarRadioLoRa();
    // Sin espacio para un ciclo nuevo: dormir y volver a intentar la cola al despertar.
    estado=DESCANSANDO; rtcMarca=0; rtcBloqueSiguiente=0; rtcPruebaId=0;
    Serial.println("MEMORIA: reintento de envio tras 150 s de Deep Sleep");
    Serial.flush();
    esp_sleep_disable_wakeup_source(ESP_SLEEP_WAKEUP_ALL);
    if(esp_sleep_enable_timer_wakeup((uint64_t)DESCANSO_MS*1000ULL)!=ESP_OK) return false;
    prepararDeepSleepBateria(DESCANSO_MS);
    esp_deep_sleep_start();
    return false;
  }
  if (!colaCrearPrueba()) return false;
  pruebaIdActual=esp_random();
  if (pruebaIdActual==0) pruebaIdActual=1;
  if (!guardarIdPrueba(pruebaIdActual)) return false;
  if (!guardarFaseTx("PENDIENTE")) return false;
  FSPrueba.remove(ARCHIVO_STOP_LOCAL);
  if (!confirmarInicio) apagarRadioLoRa();
  // Se registra el modo ANTES de crear los CSV para tolerar cortes de energia.
  if (!guardarControl("CURSO")) return false;
  if (!crearArchivoPrueba()) {
    // Conservar metadatos para diagnostico/recuperacion.
    return false;
  }
  if (!prepararInicioPruebaUtc()) {
    Serial.println("ERROR: no se pudo preparar la fecha UTC de la prueba");
    return false;
  }

  // Instante inicial de la prueba (antes de GPS y de los Deep Sleep).
  // La fecha UTC se calcula cuando el GNSS entrega hora valida.
  marcarInicioPruebaMs(millis());
  if (!limpiarTelemetriaBateriaPrueba()) {
    Serial.println("ERROR: no se pudo limpiar telemetria de la prueba anterior");
    return false;
  }
  limpiarPosicionesGPS();

  rtcMarca = 0;
  bloqueActual = 1;
  ventanasBloque = 0;
  ventanasTotales = 0;

  erroresIMU = 0;
  ventanasCongeladas = 0;


  guardarEvento(
    "INICIO_CICLO",
    String("Modo=") + nombreModoActual()
  );

  if (confirmarInicio) {
    confirmarStartLoRa(leerNumero(ARCHIVO_ORDEN));
    delay(200);
    apagarRadioLoRa();
  }
  iniciarBloqueGPS();
  return true;
}

// ============================================================
// ENVIO Y CONFIRMACION FINAL (SAVED = CONFIRMACION SUPABASE)
// ============================================================
static void transmitirPruebaPendiente(bool incompleta) {
  (void)incompleta;
  estado=TRANSMITIENDO_LORA;
  const uint8_t modoSesion=modoSeleccionado;
  bool hay=false;
  while(true) {
    if(!colaSeleccionar(false,hay)) { estado=ERROR_SISTEMA; return; }
    if(!hay) break;
    if(!revisarAlmacenamientoPrueba()) {estado=ERROR_SISTEMA;return;}
    if(leerFaseTx()=="CONFIRMADA") {
      if(!borrarPruebaYControl()) {estado=ERROR_SISTEMA;return;}
      continue;
    }
    uint8_t modoPrueba=0;String situacion;
    if(!leerControl(modoPrueba,situacion) || situacion=="CURSO" || modoPrueba!=modoSesion) {
      Serial.println("COLA: metadatos o modo incompatibles; datos conservados.");
      estado=ERROR_SISTEMA;return;
    }
    if (modoPrueba==2 && ventanasCompactadas()) {
      if (!HABILITAR_DEGRADACION_INVESTIGADOR) {
        Serial.println("COLA: conversion deshabilitada; datos conservados.");
        estado=ERROR_SISTEMA;return;
      }
      Serial.println("MEMORIA: Investigador -> Usuario; se conserva modo original e ID.");
    }
    pruebaIncompleta=(situacion=="INCOMPLETA");
    pruebaIdActual=leerIdPrueba();
    if(!pruebaIdActual) {Serial.println("COLA: falta ID; datos conservados.");estado=ERROR_SISTEMA;return;}
    Serial.printf("COLA: enviando prueba %lu | pendientes=%lu\n",
                  (unsigned long)pruebaIdActual,(unsigned long)colaCantidad());
    iniciarVigilanciaEnlace(fueraCobertura);
    while(!iniciarRadioLoRa() && !enlaceAgotado()) delay(500);
    bool stopSolicitado=false, resultado=false;
    const String fase=leerFaseTx();
    if(!enlaceAgotado() && radioLoRaActiva()) {
      if(fase=="ESPERANDO_SAVED") resultado=reenviarEndHastaSaved(modoPrueba,pruebaIncompleta,pruebaIdActual,stopSolicitado);
      else if(fase=="PENDIENTE") resultado=transmitirPruebaLoRa(modoPrueba,pruebaIncompleta,pruebaIdActual,stopSolicitado);
    }
    if(!resultado) {
      if(!estadisticasPausar()) {estado=ERROR_SISTEMA;return;}
      actualizarModuloBateria(true);
      if(obtenerCancelPendiente()) {ejecutarCancelacion(obtenerCancelPendiente());return;}
      if(!enlaceAgotado()) {
        Serial.println("COLA: error de datos o persistencia; no se borra la prueba.");
        estado=ERROR_SISTEMA;return;
      }
      fueraCobertura=true;
      if(!colaGuardarFueraCobertura(true)) {estado=ERROR_SISTEMA;return;}
      Serial.println("SIN ENLACE: prueba conservada; continua adquisicion local.");
      break; // Nunca adelantar otra prueba si la mas antigua no fue confirmada.
    }
    if(!guardarFaseTx("CONFIRMADA")) {estado=ERROR_SISTEMA;return;}
    if(!borrarPruebaYControl()) {estado=ERROR_SISTEMA;return;}
    fueraCobertura=false;
    if(!colaGuardarFueraCobertura(false)) {estado=ERROR_SISTEMA;return;}
    actualizarModuloBateria(true);
    Serial.println("SAVED: prueba liberada de LittleFS.");
    if(obtenerCancelPendiente()) {ejecutarCancelacion(obtenerCancelPendiente());return;}
    if(stopSolicitado) {
      detenidoPorOrden=true;ejecucionContinua=false;
      if(!colaGuardarModo(0)) {estado=ERROR_SISTEMA;return;}
      break; // Las demas pruebas se conservan hasta un nuevo START compatible.
    }
    // Dragino maneja un solo ID activo y libera el anterior unos segundos despues de SAVED.
    // El siguiente envio tambien espera/reintenta ACK si el receptor aun esta cerrandolo.
  }
  colaSeleccionarRaiz();
  pruebaIdActual=0;pruebaIncompleta=false;
  rtcMarca=0;rtcPruebaId=0;esperandoModo=false;
  bloqueActual=0;ventanasTotales=0;ventanasBloque=0;
  estado=ESPERANDO_ORDEN;
  if(ejecucionContinua) {
    modoSeleccionado=modoSesion;
    if(!prepararNuevoCiclo()) {estado=ERROR_SISTEMA;Serial.println("ERROR preparando ciclo; cola conservada.");}
  } else {
    modoSeleccionado=0;
    if(!radioLoRaActiva()) iniciarRadioLoRa();
    Serial.println("COLA: collar detenido, esperando START.");
  }
}

// ============================================================
// FIN DE PRUEBA: SOLO ALMACENAMIENTO LOCAL
// ============================================================

static void finalizarPruebaLocal() {
  const uint16_t cantidad = contarVentanasGuardadas();
  const uint8_t gps = contarPosicionesGPSGuardadas();
  if (cantidad != VENTANAS_TOTAL) {
    Serial.println("ERROR: faltan ventanas IMU. Archivos conservados.");
    estado = ERROR_SISTEMA;
    return;
  }
  guardarEvento("PRUEBA_COMPLETA_LOCAL", String("IMU=") + cantidad + ";GPS=" + gps);
  if (!guardarControl("COMPLETA")) {
    Serial.println("ERROR: no se pudo registrar finalizacion");
    estado = ERROR_SISTEMA;
    return;
  }
  Serial.println("\n================================");
  Serial.println(" PRUEBA COMPLETA EN LITTLEFS");
  Serial.println("================================");
  Serial.printf("IMU: %u/150 | GPS: %u/3\n", cantidad, gps);
  transmitirPruebaPendiente(false);
}

// STOP LOCAL: salida inmediata de la prueba, sin transmitir ni esperar ventanas.
// Se limpia la prueba local para poder aceptar un nuevo START por LoRa.
static void solicitarStopLocal() {
  if (estado == ESPERANDO_ORDEN) {
    if(!colaGuardarModo(0)) {estado=ERROR_SISTEMA;return;}
    ejecucionContinua=false;
    if (!radioLoRaActiva()) iniciarRadioLoRa();
    Serial.println("STOP local: ya estaba esperando orden LoRa");
    return;
  }
  if (estado != ADQUIRIENDO_GPS && estado != ADQUIRIENDO_IMU &&
      estado != DESCANSANDO && estado != PRUEBA_COMPLETA) {
    Serial.println("STOP local: no se puede interrumpir esta fase");
    return;
  }
  Serial.println("STOP LOCAL: interrumpiendo prueba y activando escucha LoRa...");
  if (estado == ADQUIRIENDO_IMU) detenerMuestreoIMU();
  rtcMarca=0;
  rtcBloqueSiguiente=0;
  ejecucionContinua=false;
  if(!colaGuardarModo(0)) {estado=ERROR_SISTEMA;return;}
  if (!borrarPruebaYControl()) {
    Serial.println("ERROR STOP local: no se pudo limpiar prueba; revisar LittleFS");
    estado=ERROR_SISTEMA;
    return;
  }
  modoSeleccionado=0;
  esperandoModo=false;
  bloqueActual=0;
  ventanasBloque=0;
  ventanasTotales=0;
  detenidoPorOrden=true;
  pruebaIncompleta=false;
  if (!iniciarRadioLoRa()) {
    Serial.println("ERROR STOP local: LoRa no pudo iniciarse");
    estado=ERROR_SISTEMA;
    return;
  }
  estado=ESPERANDO_ORDEN;
  Serial.println("STOP LOCAL OK: esperando START por LoRa");
}

// ============================================================
// COMANDOS SERIE
// ============================================================

static bool modoCompatibleCola(uint8_t modo) {
  bool hay=false;
  if(!colaSeleccionar(false,hay))return false;
  uint8_t anterior=0;String situacion;
  while(hay && leerFaseTx()=="CONFIRMADA") {
    if(!borrarPruebaYControl() || !colaSeleccionar(false,hay)) {colaSeleccionarRaiz();return false;}
  }
  const bool compatible=!hay || (leerControl(anterior,situacion) && anterior==modo && situacion!="CURSO");
  colaSeleccionarRaiz();
  return compatible;
}
static bool iniciarSesion(bool confirmarInicio) {
  if(!modoCompatibleCola(modoSeleccionado)) {
    Serial.println("COLA: hay pruebas pendientes de otro modo o sin metadatos. No se inicia.");
    return false;
  }
  if(!colaGuardarModo(modoSeleccionado))return false;
  ejecucionContinua=true;detenidoPorOrden=false;
  const uint32_t n=colaCantidad();
  if(n==UINT32_MAX)return false;
  if(n) {
    if(confirmarInicio) confirmarStartLoRa(leerNumero(ARCHIVO_ORDEN));
    transmitirPruebaPendiente(false);
    return estado!=ERROR_SISTEMA;
  }
  return prepararNuevoCiclo(confirmarInicio);
}
static void iniciarPorSerie() {
  if(estado!=ESPERANDO_ORDEN) {Serial.println("No se puede iniciar: prueba en curso.");return;}
  if(!modoTrabajoValido(modoSeleccionado)) {
    esperandoModo=true;
    Serial.println("Seleccione modo: 1=USUARIO | 2=INVESTIGADOR");return;
  }
  if(!iniciarSesion(false)) {
    ejecucionContinua=false;Serial.println("ERROR preparando nueva prueba");
  }
}

// Lectura de comandos completos: evita que "BAT_INICIAR" sea interpretado
// como "B" (borrar prueba de monitoreo) por el lector anterior de un caracter.
// Funciona con Nueva linea/CR, y acepta el comando sin fin de linea tras 300 ms.
static void ejecutarComandoSerie(const String &entrada) {
  String texto = entrada;
  texto.trim();
  texto.toUpperCase();
  if (texto.length() == 0) return;
  // No introducir accesos I2C/flash por comandos mientras se muestrea IMU.
  if (texto.startsWith("BAT_") && estado == ADQUIRIENDO_IMU) {
    Serial.println("BATERIA: ejecutar el comando fuera de la adquisicion IMU.");
    return;
  }
  // No alterar el ID de ensayo mientras hay una prueba en adquisicion o TX.
  if ((texto == "BAT_INICIAR" || texto == "BAT_REINICIAR" ||
       texto == "BAT_FINALIZAR") && estado != ESPERANDO_ORDEN) {
    Serial.println("BATERIA: iniciar, finalizar o reiniciar solo con el monitoreo detenido.");
    return;
  }
  if (atenderComandoBateria(texto)) return;
  if (texto == "D") {
    if(estado!=ESPERANDO_ORDEN && estado!=ERROR_SISTEMA) {
      Serial.println("D: detener el monitoreo antes de exportar.");return;
    }
    bool hay=false;
    if(colaSeleccionar(false,hay) && hay) {
      Serial.printf("COLA: exportando prueba mas antigua %lu\n",(unsigned long)leerIdPrueba());
      mostrarArchivoGuardado();
    } else Serial.println("COLA: sin pruebas disponibles.");
    colaSeleccionarRaiz();return;
  }
  if (texto == "B_COLA") {
    if(estado!=ESPERANDO_ORDEN && estado!=ERROR_SISTEMA) {
      Serial.println("No se permite borrar durante adquisicion");return;
    }
    if(colaGuardarModo(0) && borrarColaCompleta()) {
      colaGuardarFueraCobertura(false);fueraCobertura=false;ejecucionContinua=false;
      modoSeleccionado=0;esperandoModo=false;rtcMarca=0;rtcPruebaId=0;
      estado=ESPERANDO_ORDEN;
      if(!radioLoRaActiva()) iniciarRadioLoRa();
      Serial.println("Cola local borrada. N=iniciar prueba");
    } else Serial.println("ERROR borrando cola; archivos restantes conservados");
    return;
  }
  if (texto.length() != 1) {
    Serial.println("Comando no reconocido. N/S/B/E o BAT_INICIAR/BAT_ESTADO/BAT_EXPORTAR/BAT_FINALIZAR/BAT_REINICIAR");
    return;
  }
  const char comando = texto[0];
  if (comando == 'S') { solicitarStopLocal(); return; }
  if (comando == 'E') { mostrarEstado(); return; }
  if (comando == 'B') {
    if (estado != ESPERANDO_ORDEN && estado != ERROR_SISTEMA) {
      Serial.println("No se permite borrar durante adquisicion");
      return;
    }
    if(colaCantidad()>1) {
      Serial.println("Hay varias pruebas pendientes. B_COLA borra todas explicitamente.");return;
    }
    if (colaGuardarModo(0) && borrarColaCompleta()) {
      colaGuardarFueraCobertura(false);fueraCobertura=false;ejecucionContinua=false;
      modoSeleccionado=0;esperandoModo=false;rtcMarca=0;rtcPruebaId=0;
      estado=ESPERANDO_ORDEN;
      if(!radioLoRaActiva()) iniciarRadioLoRa();
      Serial.println("Datos borrados. N=iniciar prueba");
    } else Serial.println("ERROR borrando datos: se conservaron los archivos restantes");
    return;
  }
  if (comando == 'N') { iniciarPorSerie(); return; }
  if (esperandoModo && (comando == '1' || comando == '2')) {
    esperandoModo = false;
    modoSeleccionado = (uint8_t)(comando - '0');
    Serial.printf("Modo seleccionado: %s\n", nombreModoActual());
    iniciarPorSerie();
    return;
  }
  Serial.println("Comandos: N=iniciar | S=salir y escuchar LoRa | B=borrar | E=estado | BAT_ESTADO");
}

static void procesarComandoSerie() {
  static char linea[48] = {0};
  static size_t usados = 0;
  static uint32_t ultimaEntradaMs = 0;
  while (Serial.available()) {
    const char c = (char)Serial.read();
    if (c == '\r' || c == '\n') {
      if (usados) {
        linea[usados] = 0;
        ejecutarComandoSerie(String(linea));
        usados = 0;
      }
      continue;
    }
    if (usados >= sizeof(linea) - 1) {
      usados = 0;
      Serial.println("Comando serie demasiado largo; descartado.");
      continue;
    }
    linea[usados++] = c;
    ultimaEntradaMs = millis();
  }
  if (usados && (uint32_t)(millis() - ultimaEntradaMs) >= 300UL) {
    linea[usados] = 0;
    ejecutarComandoSerie(String(linea));
    usados = 0;
  }
}

// CANCELACION GENERAL: solo datos locales, nunca Supabase.
static void ejecutarCancelacion(uint32_t id) {
  Serial.printf("CANCEL: limpiando datos locales, orden %lu\n",(unsigned long)id);
  // No confirmar hasta haber eliminado exitosamente los archivos.
  if (!colaGuardarModo(0) || !borrarColaCompleta()) {
    Serial.println("CANCEL: fallo limpiando LittleFS; se reintentara");
    return;
  }
  if (!persistirCancelConfirmado(id)) {
    Serial.println("CANCEL: fallo persistiendo confirmacion");
    return;
  }
  colaGuardarFueraCobertura(false);fueraCobertura=false;
  rtcMarca=0;rtcBloqueSiguiente=0;rtcPruebaId=0;
  modoSeleccionado=0;esperandoModo=false;detenidoPorOrden=false;
  bloqueActual=0;ventanasBloque=0;ventanasTotales=0;
  ejecucionContinua=false;pruebaIncompleta=false;
  estado=ESPERANDO_ORDEN;
  limpiarCancelPendiente();
  if(!radioLoRaActiva()) iniciarRadioLoRa();
  confirmarCancelLoRa(id);
  Serial.println("CANCEL_ACK enviado. Esperando nuevo START");
}

// ============================================================
// SETUP
// ============================================================

void setup() {
  Serial.begin(115200);
  delay(1000);

  Serial.printf("CPU: %u MHz\n", (unsigned)getCpuFrequencyMhz());

  Serial.println();
  Serial.println("================================");
  Serial.println(" SISTEMA DE MONITOREO CAPRINO");
  Serial.println(" TTGO T-BEAM V1.2");
  Serial.println("================================");

  Serial.println("GPS: 3 mediciones para 1 posicion por bloque (3 total)");
  Serial.println("IMU: 150 ventanas");
  Serial.println("Bloques: 3");
  Serial.println("Deep Sleep: 150 segundos despues de cada bloque (incluido el tercero)");

  // Lee el reloj que conserva el ESP32 tras Deep Sleep, si ya habia
  // sido sincronizado previamente por GPS en este encendido.
  inicializarRelojUtc();

  bool hayPruebas=false;
  if (!LittleFS.begin(false) || !colaSeleccionar(true,hayPruebas) || !revisarAlmacenamientoPrueba()) {
    estado = ERROR_SISTEMA;
    return;
  }

  // El ensayo de bateria no modifica los registros de monitoreo.
  iniciarModuloBateria();

  if (!iniciarModeloArboles()) {
    Serial.println(
      "ERROR inicializando Random Forest"
    );

    estado = ERROR_SISTEMA;
    return;
  }

  // El MPU6500 se inicializa al empezar cada bloque IMU,
  // no durante la adquisicion GPS ni la espera.
  imuDisponible = false;

  Serial.println("IMU: inicializacion diferida al bloque IMU");
  Serial.println("Random Forest: OK");
  Serial.println("LittleFS: OK");

  fueraCobertura=colaFueraCobertura();
  const uint8_t modoPersistente=colaLeerModo();
  const bool sesionDetenida=colaTieneModo() && !modoTrabajoValido(modoPersistente);
  ejecucionContinua=modoTrabajoValido(modoPersistente);
  Serial.printf("COLA: %lu pruebas | %lu bytes libres\n",
                (unsigned long)colaCantidad(),(unsigned long)colaEspacioLibre());
  // Solo se continua despues de despertar del Deep Sleep propio.
  if (esp_sleep_get_wakeup_cause() == ESP_SLEEP_WAKEUP_TIMER &&
      !sesionDetenida && rtcMarca == MARCA_SLEEP &&
      rtcPruebaId != 0 && rtcPruebaId == leerIdPrueba() &&
      rtcBloqueSiguiente >= 2 && rtcBloqueSiguiente <= 4 &&
      contarVentanasGuardadas() == (rtcBloqueSiguiente - 1) * VENTANAS_BLOQUE) {
    pruebaIdActual=leerIdPrueba();
    bloqueActual = rtcBloqueSiguiente;
    modoSeleccionado = rtcModo;
    ventanasTotales = (bloqueActual - 1) * VENTANAS_BLOQUE;
    ventanasBloque = 0;
    rtcMarca = 0;
    ejecucionContinua = true;
    if (bloqueActual == 4) {
      // El tercer bloque ya finalizo. Tras sus 150 s de descanso,
      // validar archivos, transmitir LoRa y esperar SAVED.
      bloqueActual = TOTAL_BLOQUES;
      ventanasTotales = VENTANAS_TOTAL;
      Serial.println("DESPERTAR DEEP SLEEP: finalizado bloque 3; transmitiendo prueba");
      guardarEvento("FIN_DEEP_SLEEP", "Bloque=3");
      estado = PRUEBA_COMPLETA;
      finalizarPruebaLocal();
      return;
    }
    Serial.printf("DESPERTAR DEEP SLEEP: comienza GPS bloque %u/3\\n", bloqueActual);
    guardarEvento("FIN_DEEP_SLEEP", String("Bloque=") + (bloqueActual - 1));
    iniciarBloqueGPS();
    return;
  }
  rtcMarca=0;rtcPruebaId=0;
  // Tras un corte se recupera la ultima prueba en adquisicion con la regla previa de 75 ventanas.
  // Las anteriores ya estan completas y se mantienen en orden FIFO.
  estado=ESPERANDO_ORDEN;
  while(hayPruebas && leerFaseTx()=="CONFIRMADA") {
    if(!borrarPruebaYControl() || !colaSeleccionar(true,hayPruebas)) {estado=ERROR_SISTEMA;return;}
  }
  if(!sesionDetenida) {
    uint8_t modoGuardado=0;String situacion;
    if(hayPruebas) {
      if(!leerControl(modoGuardado,situacion) || !leerIdPrueba()) {
        Serial.println("COLA: datos sin metadatos validos; conservados. B_COLA=borrar cola.");
        estado=ERROR_SISTEMA;return;
      }
      if(ejecucionContinua && modoPersistente!=modoGuardado) {estado=ERROR_SISTEMA;return;}
      modoSeleccionado=modoGuardado;ejecucionContinua=true;
      if(!colaGuardarModo(modoSeleccionado)) {estado=ERROR_SISTEMA;return;}
      if(situacion=="CURSO") {
        const uint16_t ventanas=contarVentanasGuardadas();
        if(ventanas>=MIN_VENTANAS_RECUPERACION) {
          if(!guardarControl(ventanas==VENTANAS_TOTAL?"COMPLETA":"INCOMPLETA")) {estado=ERROR_SISTEMA;return;}
          Serial.printf("COLA: recuperadas %u ventanas tras interrupcion.\n",ventanas);
        } else {
          Serial.printf("Prueba interrumpida con %u ventanas: se aplica regla previa de recuperacion.\n",ventanas);
          if(!borrarPruebaYControl()) {estado=ERROR_SISTEMA;return;}
        }
      }
      transmitirPruebaPendiente(false);return;
    }
    if(ejecucionContinua) {
      modoSeleccionado=modoPersistente;
      if(!prepararNuevoCiclo())estado=ERROR_SISTEMA;
      return;
    }
  }
  colaSeleccionarRaiz();
  if (!iniciarRadioLoRa()) {
    Serial.println("ERROR LoRa al iniciar; Serial N sigue disponible");
  }
  Serial.println("Esperando START por LoRa o comando N por Serial");
  Serial.println("Comandos: N=iniciar | S=salir y escuchar LoRa | B=borrar datos | E=estado");
}

// ============================================================
// LOOP
// ============================================================

void loop() {
  actualizarModuloBateria(estado != ADQUIRIENDO_IMU);
  if (obtenerCancelPendiente()!=0) {
    ejecutarCancelacion(obtenerCancelPendiente());
    delay(20);
    return;
  }
  if (estado == ESPERANDO_ORDEN && radioLoRaActiva()) {
    uint8_t modoRecibido=0;
    uint32_t ordenId=0;
    const bool hayStart = recibirOrdenLoRa(modoRecibido,ordenId);
    // Atender CANCEL en este mismo ciclo, antes de cualquier validacion START.
    if (obtenerCancelPendiente()!=0) {
      ejecutarCancelacion(obtenerCancelPendiente());
      return;
    }
    if (hayStart) {
      if(ordenId==0 || ordenId<=leerNumero(ARCHIVO_ORDEN)) {
        if (ordenId!=0 && ordenId==leerNumero(ARCHIVO_ORDEN)) confirmarStartLoRa(ordenId);
        Serial.printf("START repetido/antiguo ignorado: orden %lu\\n",(unsigned long)ordenId);
        return;
      }
      if(!modoCompatibleCola(modoRecibido)) {
        Serial.println("START rechazado: cola pendiente de otro modo o incompleta.");return;
      }
      if(!guardarNumero(ARCHIVO_ORDEN,ordenId)) {
        Serial.println("ERROR: no se pudo guardar ID de START. No se inicia.");
        return;
      }
      detenidoPorOrden=false;
      modoSeleccionado=modoRecibido;
      esperandoModo=false;
      Serial.printf("START LoRa recibido: modo %u, orden %lu\n",
        modoRecibido,(unsigned long)ordenId);
      ejecucionContinua=true;
      // Confirmar START solo tras preparar archivos y metadatos.
      if (!iniciarSesion(true)) {
        ejecucionContinua=false;
        Serial.println("ERROR iniciando ciclo solicitado por LoRa");
      }
    }
  }
  procesarComandoSerie();
  if (estado == PRUEBA_COMPLETA) {
    finalizarPruebaLocal();
    return;
  }
  if (estado == ADQUIRIENDO_GPS) {
    EstadoAdquisicionGPS resultado =
      procesarAdquisicionGPS();

    if (
      resultado == GPS_COMPLETO ||
      resultado == GPS_TIMEOUT
    ) {
      Serial.printf(
        "GPS finalizado | bloque=%u "
        "| posiciones=%u/3\n",
        bloqueActual,
        obtenerPosicionesValidasGPS()
      );

      uint32_t duracionBackup =
        DURACION_ADQUISICION_MS +
        DURACION_SLEEP_MS;

      dormirGPS(duracionBackup);

      // Cada bloque obtiene GPS solo al comienzo. Nunca se vuelven a
      // tomar posiciones de bloques anteriores al finalizar las 150 IMU.
      if (resultado == GPS_TIMEOUT) {
        guardarEvento("GPS_NO_VALIDADO", String("bloque=") + bloqueActual);
      }
      iniciarBloqueIMU();
    }

    delay(1);
    return;
  }

  if (estado == ADQUIRIENDO_IMU) {
    if (ventanaLista) {
      procesarVentana();
    }

    if (
      estado == ADQUIRIENDO_IMU &&
      ventanasBloque >= VENTANAS_BLOQUE
    ) {
      finalizarBloqueIMU();
    }

    delay(1);
    return;
  }
}
