
#include "ModeloArboles.h"
#include "Config.h"

#include <LittleFS.h>
#include <string.h>

namespace {

const char* RUTA_MODELO = "/Modelo_TBeam_25.bin";

const uint8_t NUM_ARBOLES_MODELO = 25;
const uint8_t NUM_CARACTERISTICAS_MODELO = 19;
const uint8_t TAMANO_REGISTRO = 7;

struct EntradaArbol {
  uint32_t offset;
  uint16_t cantidadNodos;
};

EntradaArbol directorio[NUM_ARBOLES_MODELO];
bool modeloListo = false;

bool leerExacto(File &archivo, uint8_t *destino, size_t cantidad) {
  return archivo.read(destino, cantidad) == cantidad;
}

uint8_t evaluarArbol(
  File &archivo,
  uint8_t indiceArbol,
  const float caracteristicas[19]
) {
  if (indiceArbol >= NUM_ARBOLES_MODELO) return 255;

  const EntradaArbol &arbol = directorio[indiceArbol];
  uint16_t numeroNodo = 1;
  uint16_t pasos = 0;

  while (numeroNodo >= 1 && numeroNodo <= arbol.cantidadNodos) {
    pasos++;

    if (pasos > arbol.cantidadNodos) return 255;

    uint32_t posicion =
      arbol.offset +
      ((uint32_t)(numeroNodo - 1) * TAMANO_REGISTRO);

    if (!archivo.seek(posicion, SeekSet)) return 255;

    uint8_t registro[7];

    if (!leerExacto(archivo, registro, sizeof(registro))) {
      return 255;
    }

    uint8_t tag = registro[0];

    if (tag & 0x80) {
      uint8_t clase = tag & 0x03;
      return clase <= 3 ? clase : 255;
    }

    uint8_t indiceCaracteristica = tag;

    if (
      indiceCaracteristica < 1 ||
      indiceCaracteristica > NUM_CARACTERISTICAS_MODELO
    ) {
      return 255;
    }

    float umbral;
    memcpy(&umbral, &registro[1], sizeof(float));

    uint16_t hijoIzquierdo =
      (uint16_t)registro[5] |
      ((uint16_t)registro[6] << 8);

    if (
      hijoIzquierdo == 0 ||
      hijoIzquierdo > arbol.cantidadNodos
    ) {
      return 255;
    }

    uint16_t hijoDerecho = hijoIzquierdo + 1;

    if (hijoDerecho > arbol.cantidadNodos) return 255;

    float valor = caracteristicas[indiceCaracteristica - 1];

    numeroNodo = valor <= umbral ? hijoIzquierdo : hijoDerecho;
  }

  return 255;
}

} // namespace

bool iniciarModeloArboles() {
  modeloListo = false;

  Serial.println("Inicializando modelo rapido...");

  if (!LittleFS.exists(RUTA_MODELO)) {
    Serial.print("ERROR: no existe ");
    Serial.println(RUTA_MODELO);
    return false;
  }

  File archivo = LittleFS.open(RUTA_MODELO, "r");

  if (!archivo) {
    Serial.println("ERROR: no se pudo abrir el modelo.");
    return false;
  }

  uint8_t cabecera[8];

  if (!leerExacto(archivo, cabecera, sizeof(cabecera))) {
    Serial.println("ERROR: cabecera incompleta.");
    archivo.close();
    return false;
  }

  if (
    cabecera[0] != 'T' ||
    cabecera[1] != 'B' ||
    cabecera[2] != 'F' ||
    cabecera[3] != '7'
  ) {
    Serial.println("ERROR: firma del modelo incorrecta.");
    archivo.close();
    return false;
  }

  uint8_t version = cabecera[4];
  uint8_t numeroArboles = cabecera[5];
  uint8_t numeroCaracteristicas = cabecera[6];
  uint8_t tamanoRegistro = cabecera[7];

  if (
    version != 1 ||
    numeroArboles != NUM_ARBOLES_MODELO ||
    numeroCaracteristicas != NUM_CARACTERISTICAS_MODELO ||
    tamanoRegistro != TAMANO_REGISTRO
  ) {
    Serial.println("ERROR: configuracion del modelo incompatible.");
    archivo.close();
    return false;
  }

  for (uint8_t i = 0; i < NUM_ARBOLES_MODELO; i++) {
    uint8_t entrada[6];

    if (!leerExacto(archivo, entrada, sizeof(entrada))) {
      Serial.println("ERROR: directorio incompleto.");
      archivo.close();
      return false;
    }

    directorio[i].offset =
      (uint32_t)entrada[0] |
      ((uint32_t)entrada[1] << 8) |
      ((uint32_t)entrada[2] << 16) |
      ((uint32_t)entrada[3] << 24);

    directorio[i].cantidadNodos =
      (uint16_t)entrada[4] |
      ((uint16_t)entrada[5] << 8);

    if (directorio[i].cantidadNodos == 0) {
      Serial.println("ERROR: arbol vacio.");
      archivo.close();
      return false;
    }
  }

  archivo.close();
  modeloListo = true;

  Serial.println("Modelo rapido cargado correctamente.");
  Serial.print("Arboles: ");
  Serial.println(NUM_ARBOLES_MODELO);
  Serial.print("Caracteristicas: ");
  Serial.println(NUM_CARACTERISTICAS_MODELO);

  File comprobacion = LittleFS.open(RUTA_MODELO, "r");

  if (comprobacion) {
    Serial.print("Tamano modelo: ");
    Serial.print(comprobacion.size());
    Serial.println(" bytes");
    comprobacion.close();
  }

  Serial.println(
    "RAM del modelo: minima (lectura directa desde flash)"
  );

  return true;
}

bool modeloArbolesListo() {
  return modeloListo;
}

uint8_t clasificarModelo(const float caracteristicas[19]) {
  if (!modeloListo) return 255;

  uint8_t votos[4] = {0, 0, 0, 0};

  File archivo = LittleFS.open(RUTA_MODELO, "r");

  if (!archivo) return 255;

  for (uint8_t arbol = 0; arbol < NUM_ARBOLES_MODELO; arbol++) {
    uint8_t clase = evaluarArbol(
      archivo,
      arbol,
      caracteristicas
    );

    if (clase > 3) {
      archivo.close();
      return 255;
    }

    votos[clase]++;
  }

  archivo.close();

  uint8_t claseGanadora = 0;

  for (uint8_t clase = 1; clase < 4; clase++) {
    if (votos[clase] > votos[claseGanadora]) {
      claseGanadora = clase;
    }
  }

  // Solo aceptar una clase cuando supera el 50% de los 25 votos.
  // Con 25 arboles se requieren al menos 13 votos.
  if ((uint16_t)votos[claseGanadora] * 2 <= NUM_ARBOLES_MODELO) {
    return NO_IDENTIFICADO;
  }

  // Caso ambiguo exclusivamente entre Alimentandose (1) y Caminando (2).
  // Se exige mayoria absoluta y diferencia de 1 o 2 votos.
  // Ejemplos: 13-12 y 13-11 (el voto restante puede ser de otra clase).
  if ((claseGanadora == ALIMENTANDOSE || claseGanadora == CAMINANDO) &&
      abs((int)votos[ALIMENTANDOSE] - (int)votos[CAMINANDO]) <= 2) {
    return CONDICION_CONFUSA;
  }

  return claseGanadora;
}

const char* nombreClase(uint8_t clase) {
  switch (clase) {
    case 0: return "Quieto";
    case 1: return "Alimentandose";
    case 2: return "Caminando";
    case 3: return "MovimientoRapido";
    case 4: return "NoIdentificado";
    case 5: return "CondicionConfusa";
    default: return "Error";
  }
}
