#include "Caracteristicas.h"

// ============================================================
// VECTOR DE 19 CARACTERISTICAS
// ============================================================

float caracteristicas[NUM_CARACTERISTICAS];

// ============================================================
// BUFFERS GLOBALES
// ============================================================

float bufferAmag[NUM_MUESTRAS];
float bufferGmag[NUM_MUESTRAS];

float bufferAmagOrdenado[NUM_MUESTRAS];
float bufferGmagOrdenado[NUM_MUESTRAS];

float bufferAmplitudA[NUM_BINS];
float bufferPotenciaA[NUM_BINS];

float bufferAmplitudG[NUM_BINS];
float bufferPotenciaG[NUM_BINS];

// ============================================================
// MEDIA
// ============================================================

float calcularMedia(
  const float datos[],
  uint16_t cantidad
) {

  double suma = 0.0;

  for (uint16_t i = 0; i < cantidad; i++) {
    suma += datos[i];
  }

  return (float)(suma / cantidad);
}

// ============================================================
// DESVIACION ESTANDAR
// MATLAB std() -> N - 1
// ============================================================

float calcularDesviacionEstandar(
  const float datos[],
  uint16_t cantidad,
  float media
) {

  if (cantidad < 2) {
    return 0.0f;
  }

  double suma = 0.0;

  for (uint16_t i = 0; i < cantidad; i++) {

    double diferencia =
      (double)datos[i] - media;

    suma +=
      diferencia * diferencia;
  }

  return sqrt(
    suma / (cantidad - 1)
  );
}

// ============================================================
// RMS
// ============================================================

float calcularRMS(
  const float datos[],
  uint16_t cantidad
) {

  double suma = 0.0;

  for (uint16_t i = 0; i < cantidad; i++) {

    double valor = datos[i];

    suma += valor * valor;
  }

  return sqrt(
    suma / cantidad
  );
}

// ============================================================
// ORDENAR DATOS
// ============================================================

void ordenarDatos(
  float datos[],
  uint16_t cantidad
) {

  // Insertion sort.
  // Para 300 valores es suficiente y evita
  // memoria adicional.

  for (uint16_t i = 1; i < cantidad; i++) {

    float valor = datos[i];

    int j = i - 1;

    while (
      j >= 0 &&
      datos[j] > valor
    ) {

      datos[j + 1] =
        datos[j];

      j--;
    }

    datos[j + 1] =
      valor;
  }
}

// ============================================================
// PERCENTIL
// Equivalente a la interpolacion utilizada por prctile
// para nuestro vector de 300 muestras.
// ============================================================

float calcularPercentil(
  const float datosOrdenados[],
  uint16_t cantidad,
  float percentil
) {

  if (cantidad == 0) {
    return 0.0f;
  }

  if (cantidad == 1) {
    return datosOrdenados[0];
  }

  if (percentil <= 0.0f) {
    return datosOrdenados[0];
  }

  if (percentil >= 100.0f) {
    return datosOrdenados[cantidad - 1];
  }

  // MATLAB prctile:
  // posiciones centradas en (i - 0.5) / N.

  float posicion =
    ((percentil / 100.0f) * cantidad)
    - 0.5f;

  if (posicion <= 0.0f) {
    return datosOrdenados[0];
  }

  if (
    posicion >=
    (float)(cantidad - 1)
  ) {

    return datosOrdenados[
      cantidad - 1
    ];
  }

  uint16_t indiceInferior =
    (uint16_t)floorf(posicion);

  uint16_t indiceSuperior =
    indiceInferior + 1;

  float fraccion =
    posicion - indiceInferior;

  return
    datosOrdenados[indiceInferior]
    +
    fraccion *
    (
      datosOrdenados[indiceSuperior]
      -
      datosOrdenados[indiceInferior]
    );
}

// ============================================================
// PSEUDO-VELOCIDAD
//
// MATLAB:
//
// aDinamica = abs(Amag - g);
// velocidad = trapz(aDinamica) * dt;
// ============================================================

float calcularVelocidadPseudo(
  const float amag[],
  uint16_t cantidad
) {

  if (cantidad < 2) {
    return 0.0f;
  }

  double integral = 0.0;

  float anterior =
    fabsf(
      amag[0] - GRAVEDAD
    );

  for (
    uint16_t i = 1;
    i < cantidad;
    i++
  ) {

    float actual =
      fabsf(
        amag[i] - GRAVEDAD
      );

    integral +=
      (
        (double)anterior
        +
        (double)actual
      )
      * 0.5;

    anterior =
      actual;
  }

  integral *= DT_IMU;

  return (float)integral;
}

// ============================================================
// ESPECTRO OPTIMIZADO
//
// Mantiene el mismo procesamiento utilizado en MATLAB:
//
// senal = datos - mean(datos)
// Y = fft(senal)
// P2 = abs(Y/N)
// P1 = P2(1:N/2+1)
// P1(2:end-1) = 2*P1(2:end-1)
// P1(1) = 0
//
// Tambien calcula |Y|^2 para las caracteristicas
// basadas en potencia.
//
// IMPORTANTE:
//
// Seguimos calculando exactamente los bins correspondientes
// a N = 300.
//
// La optimizacion consiste en evitar llamar a sin() y cos()
// para cada combinacion k,n.
// ============================================================

void calcularEspectro(
  const float datos[],
  uint16_t cantidad,
  float media,
  float amplitud[],
  float potencia[]
) {

  uint16_t bins =
    cantidad / 2 + 1;

  // ==========================================================
  // RECORRER BINS
  // ==========================================================

  for (
    uint16_t k = 0;
    k < bins;
    k++
  ) {

    double real = 0.0;
    double imaginario = 0.0;

    // --------------------------------------------------------
    // Incremento angular correspondiente a este bin
    // --------------------------------------------------------

    double angulo =
      -2.0
      *
      PI
      *
      (double)k
      /
      (double)cantidad;

    // Solo calculamos seno y coseno una vez por bin

    double cosIncremento =
      cos(angulo);

    double sinIncremento =
      sin(angulo);

    // Fasor inicial e^(j*0)

    double cosActual = 1.0;
    double sinActual = 0.0;

    // --------------------------------------------------------
    // RECORRER LAS 300 MUESTRAS
    // --------------------------------------------------------

    for (
      uint16_t n = 0;
      n < cantidad;
      n++
    ) {

      double valor =
        (double)datos[n]
        -
        (double)media;

      // Parte real

      real +=
        valor
        *
        cosActual;

      // Parte imaginaria

      imaginario +=
        valor
        *
        sinActual;

      // ------------------------------------------------------
      // ACTUALIZAR FASOR
      //
      // e^(j theta (n+1))
      // =
      // e^(j theta n) * e^(j theta)
      // ------------------------------------------------------

      double nuevoCos =
        cosActual
        *
        cosIncremento
        -
        sinActual
        *
        sinIncremento;

      double nuevoSin =
        sinActual
        *
        cosIncremento
        +
        cosActual
        *
        sinIncremento;

      cosActual =
        nuevoCos;

      sinActual =
        nuevoSin;
    }

    // --------------------------------------------------------
    // MAGNITUD
    // --------------------------------------------------------

    double magnitud =
      sqrt(
        real * real
        +
        imaginario * imaginario
      );

    // --------------------------------------------------------
    // POTENCIA
    //
    // Equivalente a:
    // abs(Y).^2
    // --------------------------------------------------------

    potencia[k] =
      (float)(
        magnitud
        *
        magnitud
      );

    // --------------------------------------------------------
    // P2 = abs(Y/N)
    // --------------------------------------------------------

    float p1 =
      (float)(
        magnitud
        /
        cantidad
      );

    // --------------------------------------------------------
    // P1(2:end-1) = 2*P1(2:end-1)
    // --------------------------------------------------------

    if (
      k > 0 &&
      k < bins - 1
    ) {

      p1 *= 2.0f;
    }

    amplitud[k] =
      p1;
  }

  // MATLAB:
  //
  // P1(1) = 0
  // potencia(1) = 0

  amplitud[0] =
    0.0f;

  potencia[0] =
    0.0f;
}

// ============================================================
// CARACTERISTICAS ESPECTRALES
// ============================================================

void obtenerCaracteristicasEspectrales(
  const float amplitud[],
  const float potencia[],
  uint16_t numeroBins,
  float &frecuenciaDominante,
  float &energia,
  float &entropia,
  float &concentracionPico
) {

  // ==========================================================
  // FRECUENCIA DOMINANTE
  // ==========================================================

  uint16_t indiceMaximo =
    0;

  float amplitudMaxima =
    amplitud[0];

  for (
    uint16_t i = 1;
    i < numeroBins;
    i++
  ) {

    if (
      amplitud[i] >
      amplitudMaxima
    ) {

      amplitudMaxima =
        amplitud[i];

      indiceMaximo =
        i;
    }
  }

  // MATLAB:
  // frecuencias = Fs*(0:N/2)/N

  frecuenciaDominante =
    (
      (float)FRECUENCIA_IMU
      *
      indiceMaximo
    )
    /
    NUM_MUESTRAS;

  // ==========================================================
  // ENERGIA ESPECTRAL
  //
  // MATLAB:
  // sum(P1.^2)
  // ==========================================================

  double sumaEnergia =
    0.0;

  for (
    uint16_t i = 0;
    i < numeroBins;
    i++
  ) {

    double valor =
      amplitud[i];

    sumaEnergia +=
      valor * valor;
  }

  energia =
    (float)sumaEnergia;

  // ==========================================================
  // SUMA DE POTENCIA
  // ==========================================================

  double sumaPotencia =
    0.0;

  for (
    uint16_t i = 0;
    i < numeroBins;
    i++
  ) {

    sumaPotencia +=
      potencia[i];
  }

  // ==========================================================
  // ENTROPIA ESPECTRAL
  // ==========================================================

  entropia =
    0.0f;

  if (sumaPotencia > 0.0) {

    double sumaEntropia =
      0.0;

    for (
      uint16_t i = 0;
      i < numeroBins;
      i++
    ) {

      double probabilidad =
        potencia[i]
        /
        sumaPotencia;

      if (
        probabilidad > 0.0
      ) {

        sumaEntropia +=
          probabilidad
          *
          log(
            probabilidad
          );
      }
    }

    // MATLAB:
    // numeroBins = length(probA) - 1

    uint16_t binsEntropia =
      numeroBins - 1;

    entropia =
      (float)(
        -sumaEntropia
        /
        log(
          (double)binsEntropia
        )
      );
  }

  // ==========================================================
  // CONCENTRACION DEL PICO
  //
  // MATLAB:
  // pico +/- 1 bin
  // ==========================================================

  uint16_t indicePico =
    0;

  float potenciaMaxima =
    potencia[0];

  for (
    uint16_t i = 1;
    i < numeroBins;
    i++
  ) {

    if (
      potencia[i] >
      potenciaMaxima
    ) {

      potenciaMaxima =
        potencia[i];

      indicePico =
        i;
    }
  }

  uint16_t inicioPico;

  if (indicePico > 1) {

    inicioPico =
      indicePico - 1;

  } else {

    inicioPico =
      1;
  }

  uint16_t finPico =
    indicePico + 1;

  if (
    finPico >=
    numeroBins
  ) {

    finPico =
      numeroBins - 1;
  }

  double potenciaPico =
    0.0;

  if (
    inicioPico <=
    finPico
  ) {

    for (
      uint16_t i = inicioPico;
      i <= finPico;
      i++
    ) {

      potenciaPico +=
        potencia[i];
    }
  }

  if (sumaPotencia > 0.0) {

    concentracionPico =
      (float)(
        potenciaPico
        /
        sumaPotencia
      );

  } else {

    concentracionPico =
      0.0f;
  }
}

// ============================================================
// CALCULAR LAS 19 CARACTERISTICAS
// ============================================================

void calcular19Caracteristicas() {

  // ==========================================================
  // COPIAR MAGNITUDES
  // ==========================================================

  for (
    uint16_t i = 0;
    i < NUM_MUESTRAS;
    i++
  ) {

    bufferAmag[i] =
      muestrasIMU[i].amag;

    bufferGmag[i] =
      muestrasIMU[i].gmag;

    bufferAmagOrdenado[i] =
      bufferAmag[i];

    bufferGmagOrdenado[i] =
      bufferGmag[i];
  }

  // ==========================================================
  // MEDIA
  // ==========================================================

  float mediaA =
    calcularMedia(
      bufferAmag,
      NUM_MUESTRAS
    );

  float mediaG =
    calcularMedia(
      bufferGmag,
      NUM_MUESTRAS
    );

  // ==========================================================
  // DESVIACION ESTANDAR
  // ==========================================================

  float stdA =
    calcularDesviacionEstandar(
      bufferAmag,
      NUM_MUESTRAS,
      mediaA
    );

  float stdG =
    calcularDesviacionEstandar(
      bufferGmag,
      NUM_MUESTRAS,
      mediaG
    );

  // ==========================================================
  // RMS
  // ==========================================================

  float rmsA =
    calcularRMS(
      bufferAmag,
      NUM_MUESTRAS
    );

  float rmsG =
    calcularRMS(
      bufferGmag,
      NUM_MUESTRAS
    );

  // ==========================================================
  // PERCENTILES
  // ==========================================================

  ordenarDatos(
    bufferAmagOrdenado,
    NUM_MUESTRAS
  );

  ordenarDatos(
    bufferGmagOrdenado,
    NUM_MUESTRAS
  );

  float p5A =
    calcularPercentil(
      bufferAmagOrdenado,
      NUM_MUESTRAS,
      5.0f
    );

  float p95A =
    calcularPercentil(
      bufferAmagOrdenado,
      NUM_MUESTRAS,
      95.0f
    );

  float p5G =
    calcularPercentil(
      bufferGmagOrdenado,
      NUM_MUESTRAS,
      5.0f
    );

  float p95G =
    calcularPercentil(
      bufferGmagOrdenado,
      NUM_MUESTRAS,
      95.0f
    );

  // ==========================================================
  // PSEUDO-VELOCIDAD
  // ==========================================================

  float velocidadPseudo =
    calcularVelocidadPseudo(
      bufferAmag,
      NUM_MUESTRAS
    );

  // ==========================================================
  // ESPECTRO ACELEROMETRO
  // ==========================================================

  calcularEspectro(
    bufferAmag,
    NUM_MUESTRAS,
    mediaA,
    bufferAmplitudA,
    bufferPotenciaA
  );

  float frecuenciaA;
  float energiaA;
  float entropiaA;
  float concentracionA;

  obtenerCaracteristicasEspectrales(
    bufferAmplitudA,
    bufferPotenciaA,
    NUM_BINS,
    frecuenciaA,
    energiaA,
    entropiaA,
    concentracionA
  );

  // ==========================================================
  // ESPECTRO GIROSCOPIO
  // ==========================================================

  calcularEspectro(
    bufferGmag,
    NUM_MUESTRAS,
    mediaG,
    bufferAmplitudG,
    bufferPotenciaG
  );

  float frecuenciaG;
  float energiaG;

  // Estas dos variables se calculan porque la misma funcion
  // procesa el espectro completo, aunque no forman parte
  // de las 19 caracteristicas finales del giroscopio.

  float entropiaG;
  float concentracionG;

  obtenerCaracteristicasEspectrales(
    bufferAmplitudG,
    bufferPotenciaG,
    NUM_BINS,
    frecuenciaG,
    energiaG,
    entropiaG,
    concentracionG
  );

  // ==========================================================
  // VECTOR FINAL
  // ==========================================================

  caracteristicas[MEDIA_AMAG] =
    mediaA;

  caracteristicas[STD_AMAG] =
    stdA;

  caracteristicas[RMS_AMAG] =
    rmsA;

  caracteristicas[RANGO_P95_P5_AMAG] =
    p95A - p5A;

  caracteristicas[P5_AMAG] =
    p5A;

  caracteristicas[P95_AMAG] =
    p95A;

  caracteristicas[MEDIA_GMAG] =
    mediaG;

  caracteristicas[STD_GMAG] =
    stdG;

  caracteristicas[RMS_GMAG] =
    rmsG;

  caracteristicas[RANGO_P95_P5_GMAG] =
    p95G - p5G;

  caracteristicas[P5_GMAG] =
    p5G;

  caracteristicas[P95_GMAG] =
    p95G;

  caracteristicas[VELOCIDAD_PSEUDO] =
    velocidadPseudo;

  caracteristicas[FRECUENCIA_DOMINANTE_AMAG] =
    frecuenciaA;

  caracteristicas[ENERGIA_ESPECTRAL_AMAG] =
    energiaA;

  caracteristicas[FRECUENCIA_DOMINANTE_GMAG] =
    frecuenciaG;

  caracteristicas[ENERGIA_ESPECTRAL_GMAG] =
    energiaG;

  caracteristicas[ENTROPIA_ESPECTRAL_AMAG] =
    entropiaA;

  caracteristicas[CONCENTRACION_PICO_AMAG] =
    concentracionA;
}

// ============================================================
// NOMBRE DE LAS CARACTERISTICAS
// ============================================================

const char* nombreCaracteristica(
  uint8_t indice
) {

  static const char* nombres[
    NUM_CARACTERISTICAS
  ] = {

    "Media_Amag",
    "Std_Amag",
    "RMS_Amag",
    "Rango_P95_P5_Amag",
    "P5_Amag",
    "P95_Amag",

    "Media_Gmag",
    "Std_Gmag",
    "RMS_Gmag",
    "Rango_P95_P5_Gmag",
    "P5_Gmag",
    "P95_Gmag",

    "Velocidad_Pseudo",

    "Frecuencia_Dominante_Amag",
    "Energia_Espectral_Amag",

    "Frecuencia_Dominante_Gmag",
    "Energia_Espectral_Gmag",

    "Entropia_Espectral_Amag",
    "Concentracion_Pico_Amag"
  };

  if (
    indice >=
    NUM_CARACTERISTICAS
  ) {

    return "Desconocida";
  }

  return nombres[indice];
}