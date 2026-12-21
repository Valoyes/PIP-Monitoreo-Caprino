#include "RadioPIP.h"
#include "Config.h"
#include <SPI.h>
#include <LoRa.h>
#include <LittleFS.h>
#include "ColaPruebas.h"
#include <math.h>
#include <string.h>
#include <stdlib.h>
#include "Almacenamiento.h"
#include "Bateria.h"
#include "EstadisticasLoRa.h"

// Protocolo PIP 1: LE, cabecera de 12 bytes.
// magic[2]='P','C'; version[1]=1; tipo[1]; pruebaId[4];
// indice[2]; total[2]. Datos de paquetes DATA segun tipo.
// DATA GPS contiene por posicion un unixUtc de 4 bytes y el metadato
// 'T' + inicioPruebaUtc (4 bytes) y 'B' + 3*inicioBloqueImuUtc (12 bytes).
// El inicio de cada ventana se conserva individualmente en ventanas.csv.
// La fecha no se deduce del momento de la retransmision.
// START: id de orden en pruebaId, indice=modo, total=0.
// ACK: mismo pruebaId e indice que DATA; SAVED: pruebaId.
// Tipos: 1 START, 2 DATA_USUARIO, 3 DATA_GPS, 4 DATA_IMU,
//        5 ACK, 6 END, 7 SAVED.
// Todos los frames tienen CRC de radio LoRa habilitado.
// END incluye en indice cantidad de ventanas, total cantidad de paquetes.
// Dragino SOLO manda SAVED despues de confirmacion real de Render.
// Dragino debe deduplicar por pruebaId + indice (reintentos).
static constexpr uint8_t PIN_SS = 18;
static constexpr uint8_t PIN_RST = 23;
static constexpr uint8_t PIN_DIO0 = 26;
static constexpr uint8_t PIN_SCK = 5;
static constexpr uint8_t PIN_MISO = 19;
static constexpr uint8_t PIN_MOSI = 27;
static constexpr long FRECUENCIA = 915000000L;
static constexpr uint8_t CAB = 12;
static constexpr uint8_t MAX_BYTES = 255;
static constexpr uint32_t ESPERA_ACK_MS = 4000;
static constexpr uint32_t ESPERA_SAVED_MS = 6000;
static bool radioActiva = false;
static uint32_t ultimaRespuestaValida = 0;
static uint32_t limiteSilencio = MAX_SIN_ENLACE_MS;
void iniciarVigilanciaEnlace(bool fueraCobertura) {
  ultimaRespuestaValida = millis();
  limiteSilencio = fueraCobertura ? SONDEO_SIN_ENLACE_MS : MAX_SIN_ENLACE_MS;
}
bool enlaceAgotado() {
  return (uint32_t)(millis()-ultimaRespuestaValida) >= limiteSilencio;
}
static void respuestaValida() {
  ultimaRespuestaValida=millis();
  limiteSilencio=MAX_SIN_ENLACE_MS;
}

static void encabezado(uint8_t*, uint8_t, uint32_t, uint16_t, uint16_t);
// Recuperacion selectiva al recibir NACK (tipo 13) despues de END.
static bool retransmitirFaltantes(const uint8_t* bitmap, uint16_t total,
                                  uint8_t modo, uint16_t ventanas, uint32_t pruebaId);
static bool enviar(const uint8_t*, size_t);
static uint32_t cancelPendiente = 0;
static const char* ARCHIVO_CANCEL_ACK = "/ultimo_cancel_ack.txt";
uint32_t obtenerCancelPendiente() { return cancelPendiente; }
void limpiarCancelPendiente() { cancelPendiente = 0; }

// El ACK de STOP debe sobrevivir a la limpieza de la prueba y a reinicios.
static const char* ARCHIVO_STOP_CONFIRMADO = "/ultimo_stop_ack.txt";
static bool guardarStopConfirmado(uint32_t id) {
  File f=LittleFS.open(ARCHIVO_STOP_CONFIRMADO,"w");
  if(!f) return false;
  f.println(id);f.flush();f.close();return true;
}
static uint32_t leerStopConfirmado() {
  File f=LittleFS.open(ARCHIVO_STOP_CONFIRMADO,"r");
  if(!f) return 0;
  uint32_t id=(uint32_t)f.parseInt();f.close();return id;
}

enum Tipo : uint8_t {
  START = 1, DATA_USUARIO = 2, DATA_GPS = 3, DATA_IMU = 4,
  ACK = 5, END = 6, SAVED = 7, STOP = 8, STOP_ACK = 9,
  PIP_CANCEL = 10, CANCEL_ACK = 11, START_ACK = 12, NACK = 13,
  STATS = 14, STATS_ACK = 15
};
void confirmarCancelLoRa(uint32_t id) {
  uint8_t p[CAB];
  encabezado(p,CANCEL_ACK,id,0,0);
  bool ok = enviar(p,sizeof(p));
  Serial.printf("CANCEL_ACK: orden %lu, envio %s\n", (unsigned long)id, ok ? "OK" : "FALLIDO");
}
static void u16(uint8_t* p, uint16_t x) {
  p[0] = (uint8_t)x; p[1] = (uint8_t)(x >> 8);
}
static void u32(uint8_t* p, uint32_t x) {
  for (int i = 0; i < 4; ++i) p[i] = (uint8_t)(x >> (8*i));
}
static uint16_t r16(const uint8_t* p) {
  return (uint16_t)p[0] | ((uint16_t)p[1] << 8);
}
static uint32_t r32(const uint8_t* p) {
  return (uint32_t)p[0] | ((uint32_t)p[1]<<8) | ((uint32_t)p[2]<<16) | ((uint32_t)p[3]<<24);
}
static void encabezado(uint8_t* p, uint8_t tipo, uint32_t id, uint16_t indice, uint16_t total) {
  p[0]='P'; p[1]='C'; p[2]=1; p[3]=tipo;
  u32(p+4,id); u16(p+8,indice); u16(p+10,total);
}
static bool enviar(const uint8_t* p, size_t n) {
  if (!radioActiva || n > MAX_BYTES || n < CAB) return false;
  LoRa.idle();
  if (!LoRa.beginPacket()) return false;
  if (LoRa.write(p,n) != n) { LoRa.endPacket(); return false; }
  bool ok = LoRa.endPacket() == 1;
  // Volver explicitamente a RX tras transmitir (SX1276).
  LoRa.receive();
  return ok;
}
static int recibir(uint8_t* buf, size_t capacidad) {
  int n = LoRa.parsePacket();
  if (n <= 0) return 0;
  if ((size_t)n > capacidad) {
    while (LoRa.available()) LoRa.read();
    return 0;
  }
  size_t i = 0;
  while (LoRa.available() && i < (size_t)n) buf[i++] = (uint8_t)LoRa.read();
  if (i != (size_t)n || i < CAB || buf[0]!='P' || buf[1]!='C' || buf[2]!=1) {
    return 0;
  }
  if (i==CAB && buf[3]==PIP_CANCEL && r32(buf+4)!=0) {
    uint32_t id=r32(buf+4);
    File f=LittleFS.open(ARCHIVO_CANCEL_ACK,"r");
    uint32_t anterior=0;
    if(f){anterior=(uint32_t)f.parseInt();f.close();}
    if(id<=anterior) {
      Serial.printf("CANCEL %lu ya confirmado (ultimo=%lu). Reenviando ACK.\n",
                    (unsigned long)id, (unsigned long)anterior);
      confirmarCancelLoRa(id);
      return 0;
    }
    if(id>cancelPendiente) cancelPendiente=id;
    Serial.printf("CANCEL solicitado: %lu; pendiente=%lu; ultimo confirmado=%lu\n",
                  (unsigned long)id, (unsigned long)cancelPendiente, (unsigned long)anterior);
    return 0;
  }
  return (int)i;
}
// Estadisticas fuera del protocolo DATA/END original. Se envian DESPUES
// de SAVED, con ACK propio. Dragino antiguo puede ignorarlas: no se bloquea
// el monitoreo y las estadisticas quedan en LittleFS para reintento futuro.
// STATS (tipo 14, 28 bytes):
// cabecera PIP V1 (pruebaId, indice=0, total=0), version[1], modo[1],
// data_confirmados[u16], reintentos_acks[u16], reintentos_end[u16],
// nacks[u16], reenvios_selectivos[u16], duracion_tx_ms[u32].
// STATS_ACK (tipo 15) contiene solo la cabecera de 12 bytes con mismo ID.
static bool esperarStatsAck(uint32_t id) {
  uint8_t r[MAX_BYTES];
  const uint32_t t0=millis();
  while ((uint32_t)(millis()-t0)<1200u) {
    if (cancelPendiente) return false;
    const int n=recibir(r,sizeof(r));
    if (n==CAB && r[3]==STATS_ACK && r32(r+4)==id &&
        r16(r+8)==0 && r16(r+10)==0) return true;
    // SAVED duplicado por STOP pendiente: volver a confirmar STOP_ACK.
    if (n==CAB+1 && r[3]==SAVED && r32(r+4)==id && r[CAB]==1) {
      uint8_t ack[CAB];encabezado(ack,STOP_ACK,id,0,0);
      enviar(ack,sizeof(ack));
    }
    delay(5);
  }
  return false;
}
static void transmitirEstadisticasPendientes() {
  if (!radioActiva || cancelPendiente) return;
  for (uint8_t k=0;k<3;++k) {
    EstadisticasLoRa e;
    if (!estadisticasPrimeraPendiente(e)) break;
    uint8_t p[CAB+16];
    encabezado(p,STATS,e.pruebaId,0,0);
    p[CAB]=1; // version de payload STATS
    p[CAB+1]=e.modo;
    u16(p+CAB+2,e.dataConfirmados);
    u16(p+CAB+4,e.reintentosAck);
    u16(p+CAB+6,e.reintentosEnd);
    u16(p+CAB+8,e.solicitudesNack);
    u16(p+CAB+10,e.paquetesSelectivos);
    u32(p+CAB+12,e.duracionMs);
    if (!enviar(p,sizeof(p)) || !esperarStatsAck(e.pruebaId)) {
      Serial.printf("STATS: pendiente prueba %lu (receptor sin confirmacion)\n",
                    (unsigned long)e.pruebaId);
      break;
    }
    if (!estadisticasConfirmarEnvio(e.pruebaId)) {
      Serial.printf("STATS: ERROR eliminando entrega confirmada %lu de LittleFS\n",
                    (unsigned long)e.pruebaId);
      break;
    }
    Serial.printf("STATS: prueba %lu confirmada por Dragino\n",
                  (unsigned long)e.pruebaId);
  }
}
bool iniciarRadioLoRa() {
  if (radioActiva) return true;
  SPI.begin(PIN_SCK,PIN_MISO,PIN_MOSI,PIN_SS);
  LoRa.setPins(PIN_SS,PIN_RST,PIN_DIO0);
  if (!LoRa.begin(FRECUENCIA)) { Serial.println("ERROR: SX1276 LoRa"); return false; }
  LoRa.setSpreadingFactor(7);
  LoRa.setSignalBandwidth(125E3);
  LoRa.setCodingRate4(5);
  LoRa.setSyncWord(0x34);
  LoRa.enableCrc();
  LoRa.setTxPower(14);
  LoRa.receive();
  radioActiva=true;
  Serial.println("LoRa encendido: 915 MHz, SF7, BW125, CR4/5");
  return true;
}
void apagarRadioLoRa() {
  if (!radioActiva) return;
  LoRa.sleep();
  LoRa.end();
  radioActiva=false;
  Serial.println("LoRa apagado");
}
bool radioLoRaActiva() { return radioActiva; }
void confirmarStartLoRa(uint32_t id) {
  if (!radioActiva || id==0) return;
  uint8_t p[CAB]; encabezado(p,START_ACK,id,0,0);
  if (enviar(p,sizeof(p))) Serial.printf("START_ACK enviado: orden %lu\n",(unsigned long)id);
}
bool recibirOrdenLoRa(uint8_t &modo, uint32_t &ordenId) {
  if (!radioActiva) return false;
  uint8_t p[MAX_BYTES];
  int n=recibir(p,sizeof(p));
  // SAVED repetido tras terminar una prueba: repetir STOP_ACK sin reiniciar.
  if (n==CAB+1 && p[3]==SAVED && p[CAB]==1) {
    uint32_t id=r32(p+4);
    if(id!=0 && id==leerStopConfirmado()) {
      Serial.printf("LoRa: SAVED STOP repetido para prueba %lu; reenviando STOP_ACK\n",(unsigned long)id);
      uint8_t ack[CAB];encabezado(ack,STOP_ACK,id,0,0);
      enviar(ack,sizeof(ack));
    }
    return false;
  }
  if (n != CAB || p[3] != START || (r16(p+8)!=1 && r16(p+8)!=2)) return false;
  modo=(uint8_t)r16(p+8);
  ordenId=r32(p+4);
  return true;
}
// STOP/STOP_ACK usan la cabecera normal de 12 bytes.
// En SAVED se permite byte 13: 0=continuar, 1=STOP pendiente.
static void confirmarStop(uint32_t id) {
  uint8_t respuesta[CAB];
  encabezado(respuesta,STOP_ACK,id,0,0);
  enviar(respuesta,sizeof(respuesta));
}
bool recibirStopLoRa(uint32_t &ordenId) {
  if (!radioActiva) return false;
  uint8_t p[MAX_BYTES];
  int n=recibir(p,sizeof(p));
  if (n!=CAB || p[3]!=STOP) return false;
  ordenId=r32(p+4);
  confirmarStop(ordenId);
  return true;
}
static bool esperarSavedYStop(uint32_t id, uint32_t timeout, bool &detener,
                              uint8_t modo, uint16_t ventanas, uint16_t total) {
  uint32_t inicio=millis();
  uint8_t p[MAX_BYTES];
  while ((uint32_t)(millis()-inicio)<timeout) {
    if(cancelPendiente || enlaceAgotado())return false;
    int n=recibir(p,sizeof(p));
    // NACK: cabecera habitual y mapa de bits de paquetes que faltan.
    // Bit i = 1 indica que Dragino solicita retransmitir el indice i.
    const size_t bytesBitmap=(total+7u)/8u;
    if (n==(int)(CAB+bytesBitmap) && p[3]==NACK && r32(p+4)==id &&
        r16(p+8)==0 && r16(p+10)==total && total>=1 && total<=51) {
      respuestaValida();
      estadisticasAnotarNack(id);
      Serial.printf("LoRa: NACK recibido para prueba %lu; recuperando paquetes faltantes\n",
                    (unsigned long)id);
      if (!retransmitirFaltantes(p+CAB,total,modo,ventanas,id)) {
        Serial.println("ERROR: no se pudieron reconstruir/retransmitir los faltantes");
      }
      // Reenviar END fuerza una nueva verificacion en Dragino.
      return false;
    }
    if ((n==CAB || n==CAB+1) && p[3]==SAVED && r32(p+4)==id && r16(p+8)==0 && r16(p+10)==0) {
      respuestaValida();
      Serial.printf("LoRa: SAVED recibido para prueba %lu\n",(unsigned long)id);
      detener=(n>=CAB+1 && p[CAB]==1);
      if (detener) {
        if(!colaGuardarModo(0) || !guardarStopConfirmado(id)) {
          Serial.println("ERROR: no se pudo persistir STOP_ACK; se reintentara SAVED");
          return false;
        }
        confirmarStop(id);
      }
      return true;
    }
    if (n>=CAB && (p[3]!=SAVED || r32(p+4)!=id)) Serial.println("LoRa: paquete recibido, pero no coincide con SAVED esperado");
    delay(5);
  }
  return false;
}
static bool esperarRespuesta(uint8_t tipo, uint32_t id, uint16_t indice, uint32_t timeout) {
  uint32_t inicio=millis();
  uint8_t p[MAX_BYTES];
  while ((uint32_t)(millis()-inicio)<timeout) {
    if(cancelPendiente || enlaceAgotado())return false;
    int n=recibir(p,sizeof(p));
    if (n == CAB && p[3]==tipo && r32(p+4)==id &&
        (tipo==SAVED || r16(p+8)==indice)) { respuestaValida(); return true; }
    delay(5);
  }
  return false;
}
static bool enviarConAck(const uint8_t* p, size_t n, uint32_t id, uint16_t indice) {
  uint32_t intentos=0;
  while (true) {
    if(cancelPendiente || enlaceAgotado())return false;
    if (enviar(p,n) && esperarRespuesta(ACK,id,indice,ESPERA_ACK_MS)) {
      estadisticasAnotarAck(id);
      return true;
    }
    estadisticasAnotarReintentoAck(id);
    ++intentos;
    Serial.printf("LoRa: paquete %u sin ACK; reintento %lu\n",indice,(unsigned long)intentos);
    delay(500);
  }
}
static bool campo(const String& linea, uint8_t indice, String& out) {
  uint8_t k=0; size_t start=0;
  for (size_t i=0;i<=linea.length();++i) {
    if (i==linea.length() || linea[i]==',') {
      if (k==indice) { out=linea.substring(start,i); out.trim(); return true; }
      start=i+1; ++k;
    }
  }
  return false;
}
static bool siguienteVentana(File& f, uint16_t& numero, uint8_t& clase, float* caracteristicas) {
  while (f.available()) {
    String linea=f.readStringUntil('\n'); linea.trim();
    String x;
    if (!campo(linea,1,x) || x.length()==0 || x[0]<'0' || x[0]>'9') continue;
    numero=(uint16_t)x.toInt();
    if (!campo(linea,3,x) || x.length()==0) return false;
    clase=(uint8_t)x.toInt();
    if (clase>5) return false;
    if (caracteristicas) {
      for (uint8_t i=0;i<19;++i) {
        if (!campo(linea,(uint8_t)(12+i),x) || x.length()==0) return false;
        caracteristicas[i]=x.toFloat();
        if (!isfinite(caracteristicas[i])) return false;
      }
    }
    return true;
  }
  return false;
}
static bool siguienteGPS(File& f, uint8_t& bloque, int32_t& lat, int32_t& lon,
                         float& hdop, uint32_t& unixUtc) {
  while (f.available()) {
    String linea=f.readStringUntil('\n'); linea.trim();
    String x;
    if (!campo(linea,1,x) || x!="POSICION") continue;
    if (!campo(linea,2,x)) return false; bloque=(uint8_t)x.toInt();
    if (!campo(linea,5,x)) return false; hdop=x.toFloat();
    if (!campo(linea,6,x)) return false; double la=x.toDouble();
    if (!campo(linea,7,x)) return false; double lo=x.toDouble();
    if (!isfinite(la) || !isfinite(lo) || la < -90 || la > 90 || lo < -180 || lo > 180) return false;
    lat=(int32_t)llround(la*10000000.0);
    lon=(int32_t)llround(lo*10000000.0);
    // CSV antiguo: 9 columnas sin UTC. Fecha desconocida = 0.
    unixUtc=0;
    if (campo(linea,9,x)) {
      if (x.length()==0) return false;
      char* fin=nullptr;
      unsigned long valor=strtoul(x.c_str(),&fin,10);
      if (fin==x.c_str() || *fin!='\0') return false;
      unixUtc=(uint32_t)valor;
    }
    return true;
  }
  return false;
}
static void ponerFloat(uint8_t* p,float f) { memcpy(p,&f,4); }
static bool prepararGPS(uint8_t* p,size_t& longitud,bool investigador) {
  File f=FSPrueba.open("/gps.csv","r");
  if (!f) return false;
  size_t i=CAB; uint8_t count=0;
  p[i++]=0; // Cantidad de posiciones
  uint8_t bloque; int32_t lat,lon; float hdop; uint32_t unixUtc;
  while (siguienteGPS(f,bloque,lat,lon,hdop,unixUtc)) {
    if (count>=3 || i+1u+4u+4u+(investigador?4u:0u)+4u+5u+13u>MAX_BYTES) {
      f.close(); return false;
    }
    p[i++]=bloque;
    u32(p+i,(uint32_t)lat); i+=4;
    u32(p+i,(uint32_t)lon); i+=4;
    if (investigador) { ponerFloat(p+i,hdop); i+=4; }
    u32(p+i,unixUtc); i+=4; // UTC de adquisicion GPS, 0 si desconocido
    ++count;
  }
  f.close();
  p[CAB]=count;
  // Extension de inicio de prueba. No modificar cabecera ni version PIP V1.
  // El receptor reenvia el contenido completo; Render debe aceptar este formato.
  if (i+5u+13u>MAX_BYTES) return false;
  p[i++]='T'; // Indicador de inicio de prueba (UTC).
  u32(p+i,leerInicioPruebaUtc()); i+=4;
  p[i++]='B'; // Inicio de las tres adquisiciones IMU (UTC, 0 si desconocido).
  for (uint8_t b = 1; b <= 3; ++b) {
    u32(p+i, leerInicioBloqueImuUtc(b)); i+=4;
  }
  // Extension 'E': ID de ensayo + 3 mediciones (8 bytes por bloque).
  // El paquete USUARIO completo con 150 clases mide maximo 251 bytes.
  MedicionBateriaLoRa bateria[3];
  const uint32_t ensayoId = leerTelemetriaBateriaPrueba(bateria);
  if (ensayoId) {
    if (i + 29u > MAX_BYTES) return false;
    p[i++]='E';
    u32(p+i, ensayoId); i+=4;
    for (uint8_t b=0; b<3; ++b) {
      u16(p+i, bateria[b].milivoltios); i+=2;
      p[i++]=bateria[b].porcentaje;
      p[i++]=bateria[b].usb;
      u32(p+i,bateria[b].segundosUso); i+=4;
    }
  }
  longitud=i;
  return true;
}
// Reconstruye exactamente el formato de DATA originalmente transmitido desde
// los CSV persistentes. Se usa solo cuando Dragino solicita un indice puntual.
static bool reconstruirPaquete(uint8_t modo, uint16_t ventanas, uint32_t pruebaId,
                              uint16_t indice, uint16_t total,
                              uint8_t* p, size_t& len) {
  len=0;
  if ((modo!=1 && modo!=2) || pruebaId==0 || ventanas<1 || ventanas>150 ||
      total!=(modo==2 ? 1u+(ventanas+2u)/3u : 1u) || indice>=total) return false;
  const bool investigador=(modo==2);
  if (indice==0) {
    encabezado(p,investigador?DATA_GPS:DATA_USUARIO,pruebaId,0,total);
    if (!prepararGPS(p,len,investigador)) return false;
    if (!investigador) {
      if (len+2u+ventanas>MAX_BYTES) return false;
      u16(p+len,ventanas);len+=2;
      File f=FSPrueba.open("/ventanas.csv","r");
      if (!f) return false;
      uint16_t numero; uint8_t clase;
      for (uint16_t i=0;i<ventanas;++i) {
        if (!siguienteVentana(f,numero,clase,nullptr) || numero!=i+1u) {
          f.close();return false;
        }
        p[len++]=clase;
      }
      f.close();
    }
    return len<=MAX_BYTES;
  }
  if (!investigador) return false;
  encabezado(p,DATA_IMU,pruebaId,indice,total);
  File f=FSPrueba.open("/ventanas.csv","r");
  if (!f) return false;
  const uint16_t saltar=(indice-1u)*3u;
  uint16_t numero;uint8_t clase;
  for (uint16_t i=0;i<saltar;++i) {
    if (!siguienteVentana(f,numero,clase,nullptr) || numero!=i+1u) {
      f.close();return false;
    }
  }
  const uint16_t restantes=ventanas-saltar;
  const uint8_t cantidad=(uint8_t)(restantes>=3u ? 3u : restantes);
  size_t pos=CAB;
  p[pos++]=cantidad;
  for (uint8_t v=0;v<cantidad;++v) {
    float c[19];
    if (!siguienteVentana(f,numero,clase,c) || numero!=saltar+v+1u) {
      f.close();return false;
    }
    if (pos+2u+1u+19u*4u>MAX_BYTES) {f.close();return false;}
    u16(p+pos,numero);pos+=2;
    p[pos++]=clase;
    for (uint8_t k=0;k<19;++k){ponerFloat(p+pos,c[k]);pos+=4;}
  }
  f.close();
  len=pos;
  return true;
}

static bool retransmitirFaltantes(const uint8_t* bitmap, uint16_t total,
                                  uint8_t modo, uint16_t ventanas, uint32_t pruebaId) {
  uint16_t solicitados=0;
  for (uint16_t indice=0;indice<total;++indice) {
    if (!(bitmap[indice/8u] & (uint8_t)(1u<<(indice%8u)))) continue;
    ++solicitados;
    uint8_t p[MAX_BYTES];size_t len=0;
    if (!reconstruirPaquete(modo,ventanas,pruebaId,indice,total,p,len)) {
      Serial.printf("ERROR reconstruyendo DATA indice %u desde LittleFS\n",indice);
      return false;
    }
    estadisticasAnotarSelectivo(pruebaId);
    Serial.printf("LoRa: retransmision selectiva DATA indice=%u/%u\n",indice,total);
    if (!enviarConAck(p,len,pruebaId,indice)) return false;
  }
  if (!solicitados) {
    Serial.println("LoRa: NACK sin indices solicitados; reenviando END");
  } else {
    Serial.printf("LoRa: recuperados %u paquetes; verificando con END\n",solicitados);
  }
  return true;
}

// END normal: 14 bytes. END convertido: 15 bytes, modo efectivo 1,
// incompleta sin cambios y byte adicional 2 = Investigador original.
static size_t prepararEndMemoria(uint8_t* p, uint32_t id, uint16_t n,
                                 uint16_t total, uint8_t modo,
                                 bool incompleta, bool degradada) {
  encabezado(p,END,id,n,total);
  p[CAB]=modo;
  p[CAB+1]=incompleta?1:0;
  if (degradada) { p[CAB+2]=2; return CAB+3; }
  return CAB+2;
}

bool transmitirPruebaLoRa(uint8_t modo,bool incompleta,uint32_t pruebaId,bool &detener) {
  detener=false;
  if (!radioActiva || (modo!=1 && modo!=2) || pruebaId==0) return false;
  const uint8_t modoOriginal=modo;
  const bool degradada=modo==2 && ventanasCompactadas();
  if (degradada) {
    if (!HABILITAR_DEGRADACION_INVESTIGADOR) return false;
    modo=1;
  }
  File f=FSPrueba.open("/ventanas.csv","r");
  if (!f) return false;
  uint16_t n=0;
  // Recuento de ventanas validas antes de transmitir.
  uint16_t num; uint8_t clase;
  uint16_t anterior=0;
  while (siguienteVentana(f,num,clase,nullptr)) {
    if (num != anterior+1) { f.close(); return false; }
    anterior=num; ++n;
  }
  f.close();
  if (n==0 || n>150 || (!incompleta && n!=150) || (incompleta && n<MIN_VENTANAS_RECUPERACION)) return false;
  const bool investigador=(modo==2);
  const uint16_t paquetesIMU=investigador ? (n+2)/3 : 0;
  const uint16_t total=investigador ? 1+paquetesIMU : 1;
  uint8_t p[MAX_BYTES];
  size_t len=0;
  encabezado(p,investigador ? DATA_GPS : DATA_USUARIO,pruebaId,0,total);
  if (!prepararGPS(p,len,investigador)) return false;
  if (!investigador) {
    // Cabecera + GPS + metadatos T+B+E + numero ventanas + clases.
    if (len + 2u + n > MAX_BYTES) return false;
    u16(p+len,n); len+=2;
    f=FSPrueba.open("/ventanas.csv","r");
    if (!f) return false;
    uint16_t recibidas=0;
    while (recibidas<n && siguienteVentana(f,num,clase,nullptr)) {
      if (len>=MAX_BYTES) { f.close(); return false; }
      p[len++]=clase; ++recibidas;
    }
    f.close();
    if (recibidas!=n) return false;
  }
  Serial.printf("LoRa TX: prueba %lu, modo %u, %u ventanas, %u paquetes%s\n",
    (unsigned long)pruebaId,modo,n,total,incompleta?" INCOMPLETA":"");
  // Tomar como origen el PRIMER intento DATA, no el inicio de las lecturas LittleFS.
  // Mantener los contadores acumulados antes de la conversion.
  estadisticasIniciar(pruebaId,modoOriginal);
  if(!enviarConAck(p,len,pruebaId,0))return false;
  if (investigador) {
    f=FSPrueba.open("/ventanas.csv","r");
    if (!f) return false;
    uint16_t restantes=n;
    for (uint16_t paquete=1; paquete<total; ++paquete) {
      encabezado(p,DATA_IMU,pruebaId,paquete,total);
      size_t pos=CAB;
      uint8_t count=(restantes>=3) ? 3 : (uint8_t)restantes;
      p[pos++]=count;
      for (uint8_t v=0;v<count;++v) {
        float c[19];
        if (!siguienteVentana(f,num,clase,c)) { f.close(); return false; }
        u16(p+pos,num); pos+=2;
        p[pos++]=clase;
        for (uint8_t k=0;k<19;++k) { ponerFloat(p+pos,c[k]); pos+=4; }
      }
      // 12 + 1 + 3*(2+1+76)=250 bytes.
      if (pos>MAX_BYTES) { f.close(); return false; }
      if(!enviarConAck(p,pos,pruebaId,paquete)){f.close();return false;}
      restantes-=count;
      Serial.printf("LoRa TX: %u/%u paquetes\n",paquete+1,total);
    }
    f.close();
    if (restantes!=0) return false;
  }
  // Persistir ANTES del primer END: si reinicia, no repite los 51 DATA.
  {
    File fase=FSPrueba.open("/fase_tx.txt.tmp","w");
    if(!fase){Serial.println("ERROR guardando fase TX");return false;}
    const bool ok=fase.println("ESPERANDO_SAVED")>0;fase.flush();fase.close();
    if(!ok || !FSPrueba.rename("/fase_tx.txt.tmp","/fase_tx.txt"))return false;
  }
  // END se reenvia hasta recibir SAVED, sin borrar datos antes.
  const size_t longitudEnd=prepararEndMemoria(p,pruebaId,n,total,modo,incompleta,degradada);
  uint32_t intentos=0;
  while (true) {
    if(cancelPendiente || enlaceAgotado())return false;
    if (enviar(p,longitudEnd) && esperarSavedYStop(pruebaId,ESPERA_SAVED_MS,detener,modo,n,total)) {
      Serial.println("LoRa: SAVED confirmado por Dragino/Render");
      if(!estadisticasFinalizar(pruebaId)) return false;
      transmitirEstadisticasPendientes();
      return true;
    }
    estadisticasAnotarReintentoEnd(pruebaId);
    Serial.printf("LoRa: esperando SAVED, intento %lu\n",(unsigned long)++intentos);
    delay(1000);
  }
}

// Recuperacion tras un reinicio: reenviar END y responder al NACK si faltan DATA.
bool reenviarEndHastaSaved(uint8_t modo,bool incompleta,uint32_t pruebaId,bool &detener) {
  detener=false;
  if(!radioActiva || (modo!=1 && modo!=2) || pruebaId==0)return false;
  const uint8_t modoOriginal=modo;
  const bool degradada=modo==2 && ventanasCompactadas();
  if (degradada) {
    if (!HABILITAR_DEGRADACION_INVESTIGADOR) return false;
    modo=1;
  }
  File f=FSPrueba.open("/ventanas.csv","r");
  if(!f)return false;
  uint16_t n=0,num;uint8_t clase;
  while(siguienteVentana(f,num,clase,nullptr))++n;
  f.close();
  if(n==0||n>150||(!incompleta&&n!=150)||(incompleta&&n<MIN_VENTANAS_RECUPERACION))return false;
  uint16_t total=(modo==2)?1+(n+2)/3:1;
  uint8_t p[CAB+3];
  const size_t longitudEnd=prepararEndMemoria(p,pruebaId,n,total,modo,incompleta,degradada);
  estadisticasReanudar(pruebaId,modoOriginal);
  // Esta ruta solo se usa tras reinicio: existio al menos un END anterior.
  estadisticasAnotarReintentoEnd(pruebaId);
  uint32_t intentos=0;
  while(true) {
    if(cancelPendiente || enlaceAgotado())return false;
    if(enviar(p,longitudEnd) && esperarSavedYStop(pruebaId,ESPERA_SAVED_MS,detener,modo,n,total)) {
      Serial.println("LoRa: SAVED confirmado (recuperacion final)");
      if(!estadisticasFinalizar(pruebaId)) return false;
      transmitirEstadisticasPendientes();
      return true;
    }
    estadisticasAnotarReintentoEnd(pruebaId);
    Serial.printf("LoRa: esperando SAVED (solo END), intento %lu\n",(unsigned long)++intentos);
    delay(1000);
  }
}

bool persistirCancelConfirmado(uint32_t id) {
  File f=LittleFS.open(ARCHIVO_CANCEL_ACK,"w");
  if(!f)return false;
  f.println(id);f.flush();f.close();return true;
}
