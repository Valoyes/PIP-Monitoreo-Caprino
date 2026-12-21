
#include "GPS.h"
#include "Almacenamiento.h"
#include <math.h>
#include <stdint.h>
#include <sys/time.h>
#include <esp_sleep.h>

TinyGPSPlus gps;
HardwareSerial GPSSerial(1);
DatosGPS datosGPSActuales = {0.0,0.0,0,99.99f,false};
bool gpsListo=false, criterioDegradado=false, continuarSinGPS=false;

// Se agrega el instante de adquisicion de cada posicion.
struct FixGPS {
  double lat, lon;
  uint32_t sat;
  float hdop;
  bool degradado;
  uint32_t tiempoMs;
  uint32_t unixUtc; // UTC del GNSS en el instante de captura; cero si no valida.
};

static FixGPS grupo[3];
static uint8_t bloqueGPS=1, cantidad=0, intento=1;
static bool iniciado=false, estabilizado=false, pendiente=false;
static uint32_t inicioGPS=0, inicioEstabilidad=0, ultimoFix=0, ultimoReporte=0;
// Diagnostico: contadores acumulados por bloque; no modifican la adquisicion.
static uint32_t diagActualizaciones=0, diagPosInvalidas=0;
static uint32_t diagSatInsuficientes=0, diagHdopInvalidos=0, diagReiniciosEstabilidad=0;
static uint32_t marcaInicioPruebaMs=0;
static bool hayMarcaInicioPrueba=false;
static bool inicioUtcGuardado=false;

// La RAM RTC conserva esta marca durante Deep Sleep (no ante un corte
// total de alimentacion). El reloj del sistema se mantiene con el RTC
// interno del ESP32 y se corrige al recibir hora valida del GNSS.
static const uint32_t FIRMA_RELOJ_UTC = 0x55474354UL;
RTC_DATA_ATTR static uint32_t firmaRelojUtc = 0;
static bool relojSincronizado = false;
static uint32_t ultimaReferenciaGpsUtc = 0;

void inicializarRelojUtc() {
  struct timeval tv = {};
  const bool fechaValida = gettimeofday(&tv, nullptr) == 0 &&
    tv.tv_sec >= (time_t)1577836800 &&
    (uint64_t)tv.tv_sec <= UINT32_MAX;
  relojSincronizado = firmaRelojUtc == FIRMA_RELOJ_UTC && fechaValida;
  if (!relojSincronizado) firmaRelojUtc = 0;
  Serial.printf("RELOJ ESP32 UTC: %s\n",
                relojSincronizado ? "conservado por RTC" : "esperando GPS");
}

uint32_t horaUtcTTGO() {
  if (!relojSincronizado) return 0;
  struct timeval tv = {};
  if (gettimeofday(&tv, nullptr) != 0 ||
      tv.tv_sec < (time_t)1577836800 ||
      (uint64_t)tv.tv_sec > UINT32_MAX) return 0;
  return (uint32_t)tv.tv_sec;
}

void marcarInicioPruebaMs(uint32_t instanteMs) {
  marcaInicioPruebaMs = instanteMs;
  hayMarcaInicioPrueba = true;
  inicioUtcGuardado = false;

  // Si el reloj ya tiene una referencia GPS previa, registrar directamente
  // la hora del ESP32 al comenzar el ciclo, sin esperar un nuevo fix.
  const uint32_t inicioUtc = horaUtcTTGO();
  if (inicioUtc != 0 && guardarInicioPruebaUtc(inicioUtc)) {
    inicioUtcGuardado = true;
    Serial.printf("INICIO CICLO RELOJ TTGO UTC=%lu\n", (unsigned long)inicioUtc);
  }
}

// Unicamente en el primer bloque, antes del primer Deep Sleep.
// El GNSS proporciona la referencia UTC, y millis() mide cuanto
// tiempo transcurrio desde que empezo esta prueba, en el MISMO arranque.
static void actualizarInicioUtcPrueba(uint32_t instanteGnssUtc, uint32_t instanteMs) {
  if (bloqueGPS != 1 || !hayMarcaInicioPrueba || inicioUtcGuardado || !instanteGnssUtc)
    return;

  const uint32_t transcurridoMs = (uint32_t)(instanteMs - marcaInicioPruebaMs);
  // Rechazar referencias muy lejanas: no reconstruir a traves de Deep Sleep.
  if (transcurridoMs > TIMEOUT_TOTAL_GPS_MS + 30000UL) return;
  const uint32_t transcurridoS = (transcurridoMs + 500UL) / 1000UL;
  if (instanteGnssUtc <= transcurridoS) return;
  const uint32_t inicioUtc = instanteGnssUtc - transcurridoS;
  if (guardarInicioPruebaUtc(inicioUtc)) {
    inicioUtcGuardado = true;
    Serial.printf("INICIO PRUEBA GPS UTC=%lu (demora GPS=%lus)\n",
                  (unsigned long)inicioUtc, (unsigned long)transcurridoS);
  } else {
    Serial.println("ERROR: no se pudo conservar la hora UTC de inicio");
  }
}


static const uint32_t TIMEOUT_MS=TIMEOUT_TOTAL_GPS_MS;
static const uint32_t ESPACIADO_MS=1000UL;

// Velocidad aparente maxima permitida entre posiciones GPS.
static const double VELOCIDAD_MAX_M_S=12.0;

// El GPS NEO-6M emite fecha/hora UTC en NMEA. Nunca se usa millis()
// ni la hora del receptor para inventar la hora de adquisicion.
static bool anioBisiesto(uint16_t anio) {
  return (anio%4u==0u) && ((anio%100u!=0u) || (anio%400u==0u));
}

static uint32_t unixUtcGPS() {
  if (!gps.date.isValid() || !gps.time.isValid() ||
      gps.date.age()>3000UL || gps.time.age()>3000UL)
    return 0;

  const uint16_t anio=gps.date.year();
  const uint8_t mes=gps.date.month();
  const uint8_t dia=gps.date.day();
  const uint8_t hora=gps.time.hour();
  const uint8_t minuto=gps.time.minute();
  const uint8_t segundo=gps.time.second();
  // Limites compatibles con uint32 y con la validacion de Render.
  if (anio<2020 || anio>2106 || mes<1 || mes>12 ||
      hora>23 || minuto>59 || segundo>59) return 0;

  const uint8_t diasMes[] = {31,28,31,30,31,30,31,31,30,31,30,31};
  uint8_t maxDia=diasMes[mes-1];
  if (mes==2 && anioBisiesto(anio)) ++maxDia;
  if (dia<1 || dia>maxDia) return 0;

  uint32_t dias=0;
  for (uint16_t y=1970; y<anio; ++y)
    dias+=anioBisiesto(y)?366u:365u;
  for (uint8_t m=1; m<mes; ++m)
    dias+=diasMes[m-1]+((m==2 && anioBisiesto(anio))?1u:0u);
  dias+=(uint32_t)dia-1u;

  const uint64_t segundos=(((uint64_t)dias*24u+hora)*60u+minuto)*60u+segundo;
  return segundos<=UINT32_MAX ? (uint32_t)segundos : 0u;
}

// Sincroniza solo al llegar un segundo GNSS NUEVO. Si el reloj interno
// ya esta cerca, lo deja avanzar libremente. Si se desvio por Deep Sleep,
// lo ajusta al GPS antes de comenzar la proxima adquisicion IMU.
static void sincronizarRelojUtcGPS(uint32_t referenciaUtc) {
  if (referenciaUtc == 0 || referenciaUtc == ultimaReferenciaGpsUtc) return;
  ultimaReferenciaGpsUtc = referenciaUtc;

  struct timeval actual = {};
  const bool lecturaValida = relojSincronizado &&
    gettimeofday(&actual, nullptr) == 0;
  const int64_t desviacion = lecturaValida
    ? (int64_t)actual.tv_sec - (int64_t)referenciaUtc : 999999LL;

  if (lecturaValida && desviacion >= -1 && desviacion <= 1) return;

  struct timeval nueva = {};
  nueva.tv_sec = (time_t)referenciaUtc;
  nueva.tv_usec = 0;
  if (settimeofday(&nueva, nullptr) == 0) {
    relojSincronizado = true;
    firmaRelojUtc = FIRMA_RELOJ_UTC;
    Serial.printf("RELOJ TTGO SINCRONIZADO GPS UTC=%lu\n",
                  (unsigned long)referenciaUtc);
  } else {
    Serial.println("ADVERTENCIA: no se pudo sincronizar reloj TTGO");
  }
}

static double distancia(const FixGPS& a,const FixGPS& b) {
  const double r=0.017453292519943295;
  double dlat=(b.lat-a.lat)*r, dlon=(b.lon-a.lon)*r;
  double h=sin(dlat/2)*sin(dlat/2)+cos(a.lat*r)*cos(b.lat*r)*sin(dlon/2)*sin(dlon/2);
  return 12742000.0*asin(sqrt(fmin(1.0,fmax(0.0,h))));
}

// Evalua la coherencia utilizando el tiempo real transcurrido.
// Distancia maxima = velocidad maxima * intervalo temporal.
static bool parCoherente(const FixGPS& a,const FixGPS& b) {
  uint32_t dtMs=(uint32_t)(b.tiempoMs-a.tiempoMs);

  if(dtMs==0) return false;

  double distanciaMaxima=VELOCIDAD_MAX_M_S*((double)dtMs/1000.0);
  return distancia(a,b)<=distanciaMaxima;
}

void iniciarGPS() {
  Serial.printf("GPS: RX=%d TX=%d UART=%lu baudios\n",
    (int)GPS_RX,(int)GPS_TX,(unsigned long)GPS_BAUD);

  GPSSerial.setRxBufferSize(1024);
  GPSSerial.begin(GPS_BAUD,SERIAL_8N1,GPS_RX,GPS_TX);
  iniciado=true;
  Serial.println("GPS UART inicializada");
}

void actualizarDatosGPS() {
  datosGPSActuales.posicionValida=gps.location.isValid() && gps.location.age()<3000UL;

  if(datosGPSActuales.posicionValida) {
    datosGPSActuales.latitud=gps.location.lat();
    datosGPSActuales.longitud=gps.location.lng();
  }

  datosGPSActuales.satelites=
    (gps.satellites.isValid() && gps.satellites.age()<5000UL)
    ?gps.satellites.value():0;

  datosGPSActuales.hdop=
    (gps.hdop.isValid() && gps.hdop.age()<5000UL)
    ?gps.hdop.hdop():99.99f;
}

static bool cumpleCriterio() {
  return datosGPSActuales.posicionValida &&
    datosGPSActuales.satelites >= (criterioDegradado ? SATELITES_MINIMOS : SATELITES_OBJETIVO) &&
    isfinite(datosGPSActuales.hdop) &&
    datosGPSActuales.hdop < (criterioDegradado?3.5f:3.0f);
}

// Diagnostico temporal: mostrar las sentencias NMEA originales sin modificar
// los bytes entregados a TinyGPSPlus. No se envia ningun comando al receptor.
static void registrarNmeaDiagnostico(char c) {
  static char linea[256];
  static size_t longitud = 0;
  if(c == '$') {
    longitud = 0;
    linea[longitud++] = c;
    return;
  }
  if(!longitud) return;
  if(c == '\r' || c == '\n') {
    linea[longitud] = '\0';
    Serial.print("NMEA | ");
    Serial.println(linea);
    longitud = 0;
    return;
  }
  if((unsigned char)c < 32 || (unsigned char)c > 126 ||
      longitud >= sizeof(linea)-1) {
    longitud = 0;
    return;
  }
  linea[longitud++] = c;
}

void actualizarGPS() {
  while(GPSSerial.available()) {
    const char caracter = (char)GPSSerial.read();
    registrarNmeaDiagnostico(caracter);
    const bool sentenciaValida = gps.encode(caracter);
    if (sentenciaValida) {
      // Fecha/hora RMC valida aunque aun no haya una posicion aceptada.
      const uint32_t referenciaUtc = unixUtcGPS();
      sincronizarRelojUtcGPS(referenciaUtc);
      if (bloqueGPS == 1 && !inicioUtcGuardado && referenciaUtc != 0) {
        // Solo para el primer ciclo iniciado sin reloj sincronizado:
        // reconstruye su inicio usando millis() de ESTE arranque.
        actualizarInicioUtcPrueba(referenciaUtc, millis());
      }
    }

    if(!gps.location.isUpdated()) continue;

    actualizarDatosGPS();
    ++diagActualizaciones;
    if(!datosGPSActuales.posicionValida) ++diagPosInvalidas;
    if(datosGPSActuales.satelites < (criterioDegradado ? SATELITES_MINIMOS : SATELITES_OBJETIVO))
      ++diagSatInsuficientes;
    if(!isfinite(datosGPSActuales.hdop) || datosGPSActuales.hdop >= (criterioDegradado?3.5f:3.0f))
      ++diagHdopInvalidos;

    if(!cumpleCriterio()) {
      if(inicioEstabilidad!=0 || estabilizado) ++diagReiniciosEstabilidad;
      inicioEstabilidad=0;
      estabilizado=false;
      continue;
    }

    uint32_t ahora=millis();

    if(!estabilizado) {
      if(inicioEstabilidad==0) inicioEstabilidad=ahora;

      if(ahora-inicioEstabilidad<TIEMPO_ESTABILIZACION_MS)
        continue;

      estabilizado=true;
      Serial.println("GPS: criterio estable durante 5 segundos");
    }

    if(cantidad>=3 || (ultimoFix && ahora-ultimoFix<ESPACIADO_MS))
      continue;

    // Guardar coordenadas, calidad y tiempo de adquisicion.
    grupo[cantidad++]={
      datosGPSActuales.latitud,
      datosGPSActuales.longitud,
      datosGPSActuales.satelites,
      datosGPSActuales.hdop,
      criterioDegradado,
      ahora,
      horaUtcTTGO()
    };

    ultimoFix=ahora;

    Serial.printf(
      "GPS bloque=%u intento=%u fix=%u/3 HDOP=%.2f sat=%lu\n",
      bloqueGPS,intento,cantidad,datosGPSActuales.hdop,
      (unsigned long)datosGPSActuales.satelites
    );

    if(cantidad==3) pendiente=true;
  }

  actualizarDatosGPS();
}

void comenzarAdquisicionGPS(uint8_t bloque,TipoInicioGPS tipo) {
  if(iniciado) {
    GPSSerial.end();
    iniciado=false;
  }

  delay(20);
  iniciarGPS();
  gps=TinyGPSPlus();

  bloqueGPS=bloque;
  cantidad=0;
  intento=1;
  pendiente=false;

  inicioGPS=millis();
  inicioEstabilidad=0;
  ultimoFix=0;
  ultimoReporte=0;
  diagActualizaciones=0;
  diagPosInvalidas=0;
  diagSatInsuficientes=0;
  diagHdopInvalidos=0;
  diagReiniciosEstabilidad=0;

  estabilizado=false;
  gpsListo=false;
  criterioDegradado=false;
  continuarSinGPS=false;

  Serial.printf(
    "GPS bloque %u/3 | %s\n",
    bloque,
    tipo==GPS_INICIO_FRIO?"FRIO":"REACTIVACION"
  );
}

static bool guardarRepresentativo(uint8_t a,uint8_t b,uint8_t c,uint8_t n) {
  FixGPS f=grupo[a];

  if(n>=2) {
    f.lat=(grupo[a].lat+grupo[b].lat)/2.0;
    f.lon=(grupo[a].lon+grupo[b].lon)/2.0;
    f.sat=(grupo[a].sat+grupo[b].sat)/2;
    f.hdop=(grupo[a].hdop+grupo[b].hdop)/2.0f;
    f.degradado=grupo[a].degradado || grupo[b].degradado;
  }

  if(n==3) {
    f.lat=(grupo[0].lat+grupo[1].lat+grupo[2].lat)/3.0;
    f.lon=(grupo[0].lon+grupo[1].lon+grupo[2].lon)/3.0;
    f.sat=(grupo[0].sat+grupo[1].sat+grupo[2].sat)/3;
    f.hdop=(grupo[0].hdop+grupo[1].hdop+grupo[2].hdop)/3.0f;
    f.degradado=grupo[0].degradado || grupo[1].degradado || grupo[2].degradado;
  }

  // Coordenada representativa = media de las lecturas coherentes.
  // Su hora representativa es la media temporal de esas MISMAS lecturas.
  // Si una lectura carece de fecha GNSS valida, no inventamos una hora.
  const uint8_t indices[3]={a,b,c};
  uint64_t sumaUtc=0;
  bool horasValidas=true;
  for(uint8_t k=0;k<n;++k) {
    const uint32_t momento=grupo[indices[k]].unixUtc;
    if(momento==0) { horasValidas=false; break; }
    sumaUtc+=momento;
  }
  f.unixUtc=horasValidas ? (uint32_t)((sumaUtc+n/2u)/n) : 0u;

  bool ok=guardarPosicionGPS(
    bloqueGPS,1,f.lat,f.lon,f.sat,f.hdop,f.degradado,true,f.unixUtc
  );

  if(ok) {
    Serial.printf(
      "GPS representativo bloque=%u lat=%.7f lon=%.7f (%u fixes) UTC=%lu\n",
      bloqueGPS,f.lat,f.lon,n,(unsigned long)f.unixUtc
    );

    guardarEvento(
      "GPS_REPRESENTATIVO",
      String("bloque=")+bloqueGPS+";fixes="+n
    );
  }

  return ok;
}

static EstadoAdquisicionGPS finalizarPorTimeoutGPS() {
  continuarSinGPS=true;
  guardarEvento("GPS_TIMEOUT", String("bloque=")+bloqueGPS);
  Serial.println("GPS: timeout, se continua con IMU");
  return GPS_TIMEOUT;
}

EstadoAdquisicionGPS procesarAdquisicionGPS() {
  if(gpsListo) return GPS_COMPLETO;
  if(continuarSinGPS) return GPS_TIMEOUT;

  // Un unico plazo por bloque, incluido el segundo intento espacial.
  uint32_t t=millis()-inicioGPS;
  if(t>=TIMEOUT_MS) return finalizarPorTimeoutGPS();
  if(t>=INICIO_CRITERIO_DEGRADADO_MS)
    criterioDegradado=true;

  actualizarGPS();
  t=millis()-inicioGPS;
  if(t>=TIMEOUT_MS) return finalizarPorTimeoutGPS();
  if(t>=INICIO_CRITERIO_DEGRADADO_MS)
    criterioDegradado=true;

  if(pendiente) {
    pendiente=false;

    double d01=distancia(grupo[0],grupo[1]);
    double d02=distancia(grupo[0],grupo[2]);
    double d12=distancia(grupo[1],grupo[2]);

    // Comparaciones con intervalos temporales reales.
    bool c01=parCoherente(grupo[0],grupo[1]);
    bool c02=parCoherente(grupo[0],grupo[2]);
    bool c12=parCoherente(grupo[1],grupo[2]);

    Serial.printf(
      "GPS distancias %.1f %.1f %.1f m\n",
      d01,d02,d12
    );

    Serial.printf(
      "GPS coherencia: d01=%s d02=%s d12=%s | limite=%.1f m/s\n",
      c01?"OK":"NO",
      c02?"OK":"NO",
      c12?"OK":"NO",
      VELOCIDAD_MAX_M_S
    );

    bool ok=false;

    if(c01 && c02 && c12) {
      ok=guardarRepresentativo(0,1,2,3);
    }
    else if(intento==1) {
      intento=2;
      cantidad=0;
      ultimoFix=0;

      inicioEstabilidad=0;
      estabilizado=false;

      guardarEvento(
        "GPS_REINTENTO",
        String("bloque=")+bloqueGPS
      );

      Serial.println(
        "GPS: 3 fixes inconsistentes; segundo intento"
      );

      return GPS_EN_PROCESO;
    }
    else {
      // Segundo intento:
      // conservar un unico par coherente y descartar
      // la posicion aislada.

      if(c01 && !c02 && !c12)
        ok=guardarRepresentativo(0,1,2,2);

      else if(c02 && !c01 && !c12)
        ok=guardarRepresentativo(0,2,1,2);

      else if(c12 && !c01 && !c02)
        ok=guardarRepresentativo(1,2,0,2);

      else
        Serial.println(
          "GPS: sin par coherente; bloque sin posicion"
        );
    }

    if(ok) {
      gpsListo=true;
      return GPS_COMPLETO;
    }

    if(intento==2 || cantidad==3) {
      continuarSinGPS=true;
      return GPS_TIMEOUT;
    }
  }

  if(ultimoReporte==0 || millis()-ultimoReporte>=3000UL) {
    ultimoReporte=millis();

    Serial.printf(
      "GPS t=%lus sat=%lu HDOP=%.2f fixes=%u/3 criterio=%s\n",
      (unsigned long)(t/1000),
      (unsigned long)datosGPSActuales.satelites,
      datosGPSActuales.hdop,
      cantidad,
      criterioDegradado?"3 sat / HDOP<3.5":"3 sat / HDOP<3"
    );

    const uint32_t edadPos=gps.location.age();
    const uint32_t estabilidadMs=inicioEstabilidad ? (uint32_t)(millis()-inicioEstabilidad) : 0;
    Serial.printf("GPS DIAG | coord_valida=%s | edad_ms=",
                  gps.location.isValid()?"SI":"NO");
    if(gps.location.isValid()) Serial.printf("%lu",(unsigned long)edadPos);
    else Serial.print("N/A");
    Serial.printf(" | coord_reciente=%s | estabilidad_ms=%lu | estable=%s | actualizaciones=%lu | rechazos_pos=%lu | rechazos_sat=%lu | rechazos_hdop=%lu | reinicios_estab=%lu\n",
                  datosGPSActuales.posicionValida?"SI":"NO",
                  (unsigned long)estabilidadMs, estabilizado?"SI":"NO",
                  (unsigned long)diagActualizaciones,
                  (unsigned long)diagPosInvalidas,
                  (unsigned long)diagSatInsuficientes,
                  (unsigned long)diagHdopInvalidos,
                  (unsigned long)diagReiniciosEstabilidad);
  }

  return GPS_EN_PROCESO;
}

bool dormirGPS(uint32_t duracionMs) {
  if(!iniciado) return false;

  // Solicitud UBX de backup.
  // No garantiza apagado ni retencion de efemerides.
  uint8_t payload[8]={0};

  payload[0]=(uint8_t)duracionMs;
  payload[1]=(uint8_t)(duracionMs>>8);
  payload[2]=(uint8_t)(duracionMs>>16);
  payload[3]=(uint8_t)(duracionMs>>24);

  const uint8_t cab[]={0xB5,0x62,0x02,0x41,0x08,0x00};
  uint8_t a=0,b=0;

  auto sum=[&](uint8_t x){
    a+=x;
    b+=a;
  };

  for(uint8_t i=2;i<sizeof(cab);i++)
    sum(cab[i]);

  for(uint8_t x:payload)
    sum(x);

  GPSSerial.write(cab,sizeof(cab));
  GPSSerial.write(payload,sizeof(payload));
  GPSSerial.write(a);
  GPSSerial.write(b);
  GPSSerial.flush();

  GPSSerial.end();
  iniciado=false;

  Serial.println("GPS: backup solicitado (sin ACK UBX)");
  return true;
}

void limpiarPosicionesGPS() {
  cantidad=0;
  intento=1;
  pendiente=false;
}

uint8_t obtenerPosicionesValidasGPS() {
  return gpsListo?1:0;
}

bool posicionGPSValida() {
  return datosGPSActuales.posicionValida;
}

uint32_t obtenerSatelites() {
  return datosGPSActuales.satelites;
}

float obtenerHDOP() {
  return datosGPSActuales.hdop;
}

double obtenerLatitud() {
  return datosGPSActuales.latitud;
}

double obtenerLongitud() {
  return datosGPSActuales.longitud;
}

void reiniciarInicioGPS() {
  inicioGPS=millis();
  ultimoFix=0;
}

bool procesarInicioGPS() {
  return procesarAdquisicionGPS()==GPS_COMPLETO;
}
