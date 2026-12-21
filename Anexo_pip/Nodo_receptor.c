#define _DEFAULT_SOURCE
/* PIP Dragino OLG02: radio unico + cola HTTP asincrona mediante fork/curl.
   Compilar con radio.c y radio.h del SDK original. */
#define _POSIX_C_SOURCE 200809L
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <stdbool.h>
#include <string.h>
#include <signal.h>
#include <unistd.h>
#include <errno.h>
#include <fcntl.h>
#include <time.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include "radio.h"
#define CAB 12
#define MAX_FRAMES 51
#define MIN_VENTANAS_RECUPERACION 75 /* 50 % inclusive de 150 */
#define BATCH_SIZE 10
#define BASE "https://monitorero-de-ganado-caprino-en-chos.onrender.com"
#define DIR "/overlay/pip_native"
#define STATS_DIR DIR "/stats"
#define CONFIG "/etc/pip/config.sh"
#define RESP "/tmp/pip_http_resp"
#define BODY "/tmp/pip_http_body"
#define RADIO1 "/dev/spidev1.0"
#define RADIO2 "/dev/spidev2.0"
enum { START=1, DATA_USUARIO=2, DATA_GPS=3, DATA_IMU=4, ACK=5, END=6, SAVED=7, STOP=8, STOP_ACK=9, CANCEL=10, CANCEL_ACK=11, NACK=13, STATS=14, STATS_ACK=15, DATA_ALCANCE=16 };
int DEBUG_INFO=0;
static volatile sig_atomic_t running=1;
static radiodev radio;
static char token[160];
static uint32_t command_id=0, active_id=0, last_saved_id=0;
static uint16_t active_total=0;
static int active_mode=0, pending_mode=0, last_saved_stop=0;
static int stop_pending=0, saved=0, end_received=0, cancel_ack=0, stop_ack=0, start_ack=0;
static uint32_t stop_revision=0, confirmed_start_revision=0;
static uint16_t end_windows=0;
static int end_partial=0;
static char action[16]="none";
static time_t last_poll=0,last_control=0,last_saved_tx=0,last_data=0,last_upload=0;
static pid_t http_pid=0;
static int http_job=0, upload_ix=0, upload_count=0, upload_end=0;
static uint32_t http_revision=0;
static char http_action[16];
static void sigstop(int n){(void)n;running=0;}
static uint16_t r16(const uint8_t*p){return (uint16_t)p[0]|((uint16_t)p[1]<<8);}
static uint32_t r32(const uint8_t*p){return (uint32_t)p[0]|((uint32_t)p[1]<<8)|((uint32_t)p[2]<<16)|((uint32_t)p[3]<<24);}
static void w16(uint8_t*p,uint16_t x){p[0]=x&255;p[1]=x>>8;}
static void w32(uint8_t*p,uint32_t x){for(int i=0;i<4;i++)p[i]=(x>>(8*i))&255;}
static void head(uint8_t*p,int type,uint32_t id,uint16_t ix,uint16_t total){p[0]='P';p[1]='C';p[2]=1;p[3]=type;w32(p+4,id);w16(p+8,ix);w16(p+10,total);}
static void path(char*p,size_t n,uint32_t id,int ix){snprintf(p,n,DIR"/%lu_%03d.bin",(unsigned long)id,ix);}
static bool save_file(const char*p,const void*b,size_t n){char t[256];snprintf(t,sizeof(t),"%s.tmp",p);FILE*f=fopen(t,"wb");if(!f)return false;bool ok=fwrite(b,1,n,f)==n; if(fflush(f))ok=false; if(fclose(f))ok=false;if(!ok){unlink(t);return false;}if(rename(t,p)){unlink(t);return false;}return true;}
static bool save_packet(uint32_t id,int ix,const uint8_t*b,size_t n){char p[256];path(p,sizeof(p),id,ix);struct stat st;if(!stat(p,&st)){if((size_t)st.st_size!=n)return false;uint8_t old[256];FILE*f=fopen(p,"rb");if(!f)return false;bool same=fread(old,1,n,f)==n&&!memcmp(old,b,n);fclose(f);return same;}return save_file(p,b,n);}
static bool has_packet(uint32_t id,int ix){char p[256];path(p,sizeof(p),id,ix);return access(p,R_OK)==0;}
static bool all_packets(void){if(!active_id||!active_total)return false;for(int i=0;i<active_total;i++)if(!has_packet(active_id,i))return false;return true;}
static int ready_packets(void){int n=0;if(!active_id||!active_total)return 0;for(int ix=upload_ix;ix<active_total&&n<BATCH_SIZE;ix++){if(!has_packet(active_id,ix))break;n++;}return n;}
/* Conversion por memoria: DATA_USUARIO y END extendido se guardan
   aparte. No se pisan los DATA/END de Investigador, ni se cambia el modo
   solicitado. Los indices 1000/1001 son exclusivos del almacenamiento local. */
#define CONV_DATA 1000
#define CONV_END 1001
static size_t read_packet(uint32_t id,int ix,uint8_t *p){
    char name[256];path(name,sizeof(name),id,ix);
    FILE *f=fopen(name,"rb");if(!f)return 0;
    size_t n=fread(p,1,256,f);
    bool ok=!ferror(f)&&feof(f)&&n>=CAB&&n<=255;
    fclose(f);return ok?n:0;
}
static bool valid_user_data(uint32_t id,const uint8_t *p,size_t n){
    return n>CAB&&n<=255&&p[0]=='P'&&p[1]=='C'&&p[2]==1&&p[3]==DATA_USUARIO&&
           r32(p+4)==id&&id&&r16(p+8)==0&&r16(p+10)==1;
}
static bool valid_conversion_end(uint32_t id,const uint8_t *p,size_t n){
    if(n!=CAB+3||p[0]!='P'||p[1]!='C'||p[2]!=1||p[3]!=END||!id||r32(p+4)!=id||
       r16(p+10)!=1||p[CAB]!=1||p[CAB+1]>1||p[CAB+2]!=2)return false;
    unsigned count=r16(p+8);
    return count<=150&&(p[CAB+1]?count>=MIN_VENTANAS_RECUPERACION:count==150);
}
static bool conversion_pending(uint32_t id){return id&&has_packet(id,CONV_DATA);}
static bool conversion_ready(uint32_t id){
    uint8_t data[256],end[256];
    return id&&valid_user_data(id,data,read_packet(id,CONV_DATA,data))&&
           valid_conversion_end(id,end,read_packet(id,CONV_END,end));
}
static bool conversion_write(uint32_t id,int ix,const uint8_t *p,size_t n){
    char name[256],tmp[280];path(name,sizeof(name),id,ix);
    uint8_t old[256];
    if(has_packet(id,ix)){
        if(read_packet(id,ix,old)!=n||memcmp(old,p,n))return false;
    }else{
        snprintf(tmp,sizeof(tmp),"%s.tmp",name);
        FILE *f=fopen(tmp,"wb");if(!f)return false;
        bool ok=fwrite(p,1,n,f)==n;
        if(fflush(f)||fsync(fileno(f)))ok=false;
        if(fclose(f))ok=false;
        if(!ok||rename(tmp,name)){unlink(tmp);return false;}
    }
    int fd=open(DIR,O_RDONLY|O_DIRECTORY);if(fd<0)return false;
    int rc=fsync(fd),err=errno;close(fd);
    if(rc==0)return true;
    if(err==EINVAL||err==ENOTSUP){sync();return true;}
    return false;
}
static void tx(const uint8_t*p,int n){single_tx(&radio,(uint8_t*)p,n);rxlora(&radio,RXMODE_SCAN);}
static void control(int type,uint32_t id,int ix,int total){uint8_t p[CAB];head(p,type,id,ix,total);printf("TX tipo=%d id=%lu ix=%d total=%d\n",type,(unsigned long)id,ix,total);fflush(stdout);tx(p,CAB);}
/* Estadisticas independientes de DATA/END. Un JSON por prueba, pendiente
   de entrega al backend. No se toca la ruta HTTP actual hasta actualizar Render. */
static void stats_path(char *p,size_t n,uint32_t id,const char *ext){
    snprintf(p,n,STATS_DIR"/%lu.%s",(unsigned long)id,ext);
}
/* Escritura persistente: datos sincronizados y publicacion atomica. */
static bool stats_sync_dir(void){
    int fd=open(STATS_DIR,O_RDONLY|O_DIRECTORY);
    if(fd<0)return false;
    int rc=fsync(fd), err=errno;
    close(fd);
    if(rc==0)return true;
    /* Algunos sistemas de archivos embebidos no soportan fsync de directorio. */
    if(err==EINVAL||err==ENOTSUP){sync();return true;}
    return false;
}
static bool stats_write(const char *p,const void *b,size_t n){
    char t[256];
    int len=snprintf(t,sizeof(t),"%s.tmp",p);
    if(len<0||(size_t)len>=sizeof(t))return false;
    FILE *f=fopen(t,"wb");
    if(!f)return false;
    bool ok=fwrite(b,1,n,f)==n;
    if(fflush(f)||fsync(fileno(f)))ok=false;
    if(fclose(f))ok=false;
    if(!ok||rename(t,p)){unlink(t);return false;}
    return stats_sync_dir();
}
/* El contador mide intentos TX de SAVED, no recepciones en la TTGO.
   Se guarda antes de transmitir, incluso para un END de la prueba anterior. */
static int stats_saved_count(uint32_t id,uint32_t *count){
    char p[256];stats_path(p,sizeof(p),id,"saved");
    FILE *f=fopen(p,"rb");
    if(!f)return errno==ENOENT?0:-1;
    uint8_t b[4];
    bool ok=fread(b,1,sizeof(b),f)==sizeof(b)&&fgetc(f)==EOF&&!ferror(f);
    fclose(f);
    if(!ok)return -1;
    *count=r32(b);
    return 1;
}
static void stats_count_saved(uint32_t id){
    uint32_t count=0;
    int status=stats_saved_count(id,&count);
    char p[256];stats_path(p,sizeof(p),id,"saved");
    if(status<0){fprintf(stderr,"STATS: contador SAVED ilegible id=%lu\n",(unsigned long)id);return;}
    if(count<UINT32_MAX)++count;
    uint8_t b[4];w32(b,count);
    if(!stats_write(p,b,sizeof(b)))fprintf(stderr,"STATS: error guardando contador SAVED id=%lu\n",(unsigned long)id);
}
static bool stats_receive(const uint8_t *p,size_t n){
    if(n!=CAB+16||p[CAB]!=1||(p[CAB+1]!=1&&p[CAB+1]!=2)||r16(p+8)||r16(p+10))return false;
    uint32_t id=r32(p+4);
    if(!id)return false;
    char dest[256],raw[57],match[90],body[768];
    const char *hex="0123456789abcdef";
    for(size_t i=0;i<n;i++){raw[2*i]=hex[p[i]>>4];raw[2*i+1]=hex[p[i]&15];}
    raw[2*n]=0;
    snprintf(match,sizeof(match),"\"stats_hex\":\"%s\"",raw);
    stats_path(dest,sizeof(dest),id,"json");
    FILE *f=fopen(dest,"rb");
    if(f){
        size_t z=fread(body,1,sizeof(body)-1,f);
        bool ok=feof(f)&&!ferror(f);
        fclose(f);body[z]=0;
        /* Un reenvio identico no cambia las metricas ya registradas. */
        if(!ok||!strstr(body,match)||!stats_sync_dir()){
            fprintf(stderr,"STATS: conflicto o error de persistencia id=%lu; SIN ACK\n",(unsigned long)id);
            return false;
        }
        printf("STATS duplicado id=%lu\n",(unsigned long)id);
    }else{
        if(errno!=ENOENT)return false;
        uint32_t sent=0;
        int status=stats_saved_count(id,&sent);
        char sent_json[24]="null",retry_json[24]="null";
        if(status==1&&sent){
            snprintf(sent_json,sizeof(sent_json),"%lu",(unsigned long)sent);
            snprintf(retry_json,sizeof(retry_json),"%lu",(unsigned long)(sent-1));
        }
        int z=snprintf(body,sizeof(body),
            "{\"collar_id\":\"collar-01\",\"test_id\":%lu,\"version\":1,\"mode\":%u,"
            "\"data_confirmados\":%u,\"reintentos_acks\":%u,\"reintentos_end\":%u,"
            "\"nacks\":%u,\"reenvios_selectivos\":%u,\"duracion_tx_ms\":%lu,"
            "\"saved_tx\":%s,\"reintentos_saved\":%s,\"stats_hex\":\"%s\"}\n",
            (unsigned long)id,(unsigned)p[CAB+1],(unsigned)r16(p+CAB+2),
            (unsigned)r16(p+CAB+4),(unsigned)r16(p+CAB+6),(unsigned)r16(p+CAB+8),
            (unsigned)r16(p+CAB+10),(unsigned long)r32(p+CAB+12),sent_json,retry_json,raw);
        if(z<0||(size_t)z>=sizeof(body)||!stats_write(dest,body,(size_t)z)){
            fprintf(stderr,"STATS: error guardando prueba %lu; SIN ACK\n",(unsigned long)id);
            return false;
        }
        printf("STATS guardado id=%lu ACK_reint=%u END_reint=%u SAVED_reint=%s T=%lu ms\n",
            (unsigned long)id,(unsigned)r16(p+CAB+4),(unsigned)r16(p+CAB+6),retry_json,
            (unsigned long)r32(p+CAB+12));
    }
    control(STATS_ACK,id,0,0);
    return true;
}
static void send_saved(uint32_t id,int stop){stats_count_saved(id);uint8_t p[13];head(p,SAVED,id,0,0);p[12]=stop?1:0;printf("TX SAVED id=%lu stop=%d\n",(unsigned long)id,stop);fflush(stdout);tx(p,13);last_saved_tx=time(NULL);}
/* La cabecera PIP se conserva. NACK lleva un bitmap de indices faltantes;
   bit 1 = paquete no disponible en el almacenamiento persistente. */
static void send_missing(void){
  if(!active_id||!active_total||active_total>MAX_FRAMES||!end_received||all_packets())return;
  uint8_t p[CAB+(MAX_FRAMES+7)/8]={0};
  head(p,NACK,active_id,0,active_total);
  unsigned count=0;
  for(unsigned i=0;i<active_total;++i){
    if(!has_packet(active_id,(int)i)){
      p[CAB+i/8]|=(uint8_t)(1u<<(i%8));
      ++count;
    }
  }
  printf("TX NACK id=%lu faltantes=%u total=%u\n",(unsigned long)active_id,count,active_total);
  fflush(stdout);
  tx(p,CAB+(active_total+7)/8);
}
static bool config_token(void){FILE*f=fopen(CONFIG,"r");if(!f){fprintf(stderr,"Falta " CONFIG "\n");return false;}char line[512];while(fgets(line,sizeof(line),f)){char*eq=strchr(line,'=');if(!eq)continue;*eq++=0;if(strcmp(line,"PIP_API_TOKEN")&&strcmp(line,"PIP_IMPORT_TOKEN"))continue;eq[strcspn(eq,"\r\n")]=0;if(*eq=='\''||*eq=='\"'){char q=*eq++;char*e=strrchr(eq,q);if(e)*e=0;}snprintf(token,sizeof(token),"%s",eq);if(*token)break;}fclose(f);return *token!=0;}
static bool parse_true(const char*s,const char*k){char pat[64];snprintf(pat,sizeof(pat),"\"%s\"",k);const char*p=strstr(s,pat);if(!p)return false;p=strchr(p,':');if(!p)return false;p++;while(*p==' '||*p=='\t'||*p=='\r'||*p=='\n')p++;return strncmp(p,"true",4)==0&&(p[4]==','||p[4]=='}'||p[4]==' '||p[4]=='\n'||p[4]=='\r');}
static bool parse_int(const char*s,const char*k,uint32_t*out){char pat[64];snprintf(pat,sizeof(pat),"\"%s\"",k);char*p=strstr(s,pat);if(!p)return false;p=strchr(p,':');if(!p)return false;*out=(uint32_t)strtoul(p+1,NULL,10);return true;}
static bool parse_str(const char*s,const char*k,char*out,size_t n){char pat[64];snprintf(pat,sizeof(pat),"\"%s\"",k);char*p=strstr(s,pat);if(!p)return false;p=strchr(p,':');if(!p)return false;p=strchr(p,'\"');if(!p)return false;char*e=strchr(++p,'\"');if(!e)return false;size_t z=(size_t)(e-p);if(z>=n)return false;memcpy(out,p,z);out[z]=0;return true;}
static char*read_response(void){static char b[4096];FILE*f=fopen(RESP,"rb");if(!f)return NULL;size_t n=fread(b,1,sizeof(b)-1,f);fclose(f);b[n]=0;return b;}
/* El proceso hijo hace HTTPS sin bloquear los ACK de radio. */
static bool http_start(int job,const char*endpoint,const char*body){if(http_pid)return false;if(body&&!save_file(BODY,body,strlen(body)))return false;unlink(RESP);unlink("/tmp/pip_http_status");pid_t p=fork();if(p<0)return false;if(p==0){char hdr[240];snprintf(hdr,sizeof(hdr),"X-Import-Token: %s",token);const char*url=endpoint;const char*args[24];int i=0;args[i++]="curl";args[i++]="-sS";args[i++]="--connect-timeout";args[i++]="5";args[i++]="--max-time";args[i++]="20";args[i++]="-H";args[i++]=hdr;if(body){args[i++]="-H";args[i++]="Content-Type: application/json";args[i++]="--data-binary";args[i++]="@" BODY;}args[i++]="-o";args[i++]=RESP;args[i++]="-w";args[i++]="\n%{http_code}\n";args[i++]=url;args[i]=NULL;freopen("/tmp/pip_http_status","w",stdout);execvp("curl",(char*const*)args);_exit(127);}http_pid=p;http_job=job;return true;}
static bool http_ok(void){FILE*f=fopen("/tmp/pip_http_status","r");if(!f)return false;int code=0;fscanf(f,"%d",&code);fclose(f);return code>=200&&code<300;}
static bool make_hex(uint32_t id,int ix,char*out,size_t n){char p[256];path(p,sizeof(p),id,ix);FILE*f=fopen(p,"rb");if(!f)return false;uint8_t b[256];size_t z=fread(b,1,sizeof(b),f);fclose(f);if(z<12||z*2+1>n)return false;const char*h="0123456789abcdef";for(size_t i=0;i<z;i++){out[i*2]=h[b[i]>>4];out[i*2+1]=h[b[i]&15];}out[z*2]=0;return true;}
static void store_state(void){char s[256];snprintf(s,sizeof(s),"%lu %u %d %d %d %u %d %d %lu %d %lu %lu %d\n",(unsigned long)active_id,active_total,active_mode,stop_pending,end_received,end_windows,end_partial,saved,(unsigned long)last_saved_id,last_saved_stop,(unsigned long)stop_revision,(unsigned long)confirmed_start_revision,upload_ix);if(!save_file(DIR"/state",s,strlen(s)))fprintf(stderr,"ERROR guardando estado\n");}
static void load_state(void){FILE*f=fopen(DIR"/state","r");if(!f)return;unsigned long a=0,b=0,rev=0,confirmed=0;int ix=0;int c=fscanf(f,"%lu %hu %d %d %d %hu %d %d %lu %d %lu %lu %d",&a,&active_total,&active_mode,&stop_pending,&end_received,&end_windows,&end_partial,&saved,&b,&last_saved_stop,&rev,&confirmed,&ix);fclose(f);if(c>=10){active_id=(uint32_t)a;last_saved_id=(uint32_t)b;stop_revision=c>=11?(uint32_t)rev:0;confirmed_start_revision=c>=12?(uint32_t)confirmed:0;upload_ix=(c>=13&&ix>=0&&ix<=active_total)?ix:0;}else{active_id=0;active_total=0;end_received=0;saved=0;stop_revision=0;upload_ix=0;}}
static void finish_test(void){if(!active_id||!saved)return;last_saved_id=active_id;last_saved_stop=stop_pending;active_id=0;active_total=0;end_received=0;saved=0;upload_ix=0;store_state();if(!stop_pending&&active_mode){pending_mode=active_mode;command_id++;last_control=0;}else if(stop_pending){active_mode=0;pending_mode=0;}}
static void handle_http(void){if(!http_pid)return;int st=0;pid_t p=waitpid(http_pid,&st,WNOHANG);if(p==0)return;if(p<0)return;http_pid=0;int job=http_job;http_job=0;char*s=read_response();bool ok=WIFEXITED(st)&&WEXITSTATUS(st)==0&&http_ok();if(!ok){printf("HTTP error job=%d: %.150s\n",job,s?s:"");return;}if(job==1){uint32_t rev=0,mode=0;char act[16];if(!s||!parse_int(s,"revision",&rev)||!parse_str(s,"action",act,sizeof(act)))return;if(!rev||!strcmp(act,"none"))return;if(!strcmp(act,"cancel")){if(strcmp(action,"cancel")||command_id!=rev){command_id=rev;strcpy(action,"cancel");cancel_ack=0;last_control=0;printf("Render CANCEL revision=%lu\n",(unsigned long)rev);}return;}if(!strcmp(action,"cancel"))return;if(!strcmp(act,"stop")){if(strcmp(action,"stop")||command_id!=rev){command_id=rev;strcpy(action,"stop");stop_pending=1;stop_revision=rev;pending_mode=0;store_state();printf("Render STOP revision=%lu\n",(unsigned long)rev);}return;}if(!strcmp(act,"start")&&rev==confirmed_start_revision)return;if(!strcmp(act,"start")&&parse_int(s,"mode",&mode)&&(mode==1||mode==2)){if(command_id!=rev||strcmp(action,"start")){command_id=rev;strcpy(action,"start");pending_mode=(int)mode;active_mode=(int)mode;start_ack=0;last_control=0;printf("Render START revision=%lu modo=%lu\n",(unsigned long)rev,(unsigned long)mode);}}}
else if(job==2){
    uint32_t response_id=0;
    bool id_present=s&&parse_int(s,"test_id",&response_id);
    bool id_ok=id_present&&response_id==active_id;
    bool response_saved=id_ok&&parse_true(s,"saved");
    /* El backend devuelve test_id en su respuesta de lote.
       No avanzar si falta o pertenece a otra prueba. */
    if(!id_ok){printf("HTTP lote sin test_id valido: %.150s\n",s?s:"");upload_count=0;upload_end=0;return;}
    if(upload_end && response_saved){
        saved=1;store_state();
        printf("Render confirma guardado id=%lu\n",(unsigned long)active_id);
        send_saved(active_id,stop_pending);
    }else if(!upload_end){
        upload_ix+=upload_count;
        store_state();
        printf("Lote HTTP confirmado: %d/%u paquetes\n",upload_ix,active_total);
    }else{
        printf("END HTTP confirmado, sin saved:true valido; se reintentara END\n");
    }
    upload_count=0;upload_end=0;
}
else if(job==3){char estado[24];if(s&&parse_str(s,"estado",estado,sizeof(estado))&&!strcmp(estado,"OK")){printf("Orden confirmada en Render rev=%lu\n",(unsigned long)http_revision);if(!strcmp(http_action,"cancel")){strcpy(action,"none");cancel_ack=0;pending_mode=0;active_mode=0;active_id=0;active_total=0;end_received=0;saved=0;stop_pending=0;upload_ix=0;store_state();}else if(!strcmp(http_action,"stop")){strcpy(action,"none");stop_pending=0;stop_revision=0;store_state();}else if(!strcmp(http_action,"start")){confirmed_start_revision=http_revision;strcpy(action,"none");start_ack=0;store_state();} }}
}
static void ack_command(const char*a,uint32_t rev){if(!rev){printf("Confirmacion %s pendiente: revision=0, esperando consultar Render\n",a);return;}char body[128];snprintf(body,sizeof(body),"{\"revision\":%lu,\"confirmed\":true}",(unsigned long)rev);if(http_start(3,BASE"/api/dragino/command/ack",body)){http_revision=rev;snprintf(http_action,sizeof(http_action),"%s",a);}}
/* DATA_ALCANCE (16), PC v1, little endian. CAB: id=campana,
   ix=paquete (1..total), total=previstos. Payload desde byte 12:
   rafaga u32, fecha UTC Unix u32, lat/lon TTGO i32 E7,
   lat/lon receptor i32 E7, GPS valido u8 (0/1). Resto: relleno opcional.
   Sin ACK y sin modificar el estado de una prueba normal. */
#define ALCANCE_DIR DIR "/alcance"
#define ALCANCE_MIN_BYTES 37
static double alcance_e7(const uint8_t *p){
    uint32_t u=r32(p);
    int64_t s=u>=UINT32_C(2147483648)?(int64_t)u-INT64_C(4294967296):(int64_t)u;
    return (double)s/10000000.0;
}
static bool alcance_utc(uint32_t epoch,char *out,size_t n){
    time_t t=(time_t)epoch;
    struct tm tm;
    if(epoch<UINT32_C(1577836800)||(uint64_t)t!=(uint64_t)epoch||!gmtime_r(&t,&tm))return false;
    return strftime(out,n,"%Y-%m-%dT%H:%M:%SZ",&tm)>0;
}
static bool alcance_write(const char *dest,const char *body,size_t len){
    char tmp[256];
    int z=snprintf(tmp,sizeof(tmp),"%s.tmp",dest);
    if(z<0||(size_t)z>=sizeof(tmp))return false;
    FILE *f=fopen(tmp,"wb");
    if(!f)return false;
    bool ok=fwrite(body,1,len,f)==len;
    if(fflush(f)||fsync(fileno(f)))ok=false;
    if(fclose(f))ok=false;
    if(!ok||rename(tmp,dest)){unlink(tmp);return false;}
    int fd=open(ALCANCE_DIR,O_RDONLY|O_DIRECTORY);
    if(fd<0)return false;
    int rc=fsync(fd),err=errno;close(fd);
    return rc==0||err==EINVAL||err==ENOTSUP;
}
static bool alcance_receive(const uint8_t *p,size_t n,double rssi,double snr){
    if(n<ALCANCE_MIN_BYTES||n>255||p[36]>1)return false;
    uint32_t id=r32(p+4),burst=r32(p+12),epoch=r32(p+16);
    unsigned ix=r16(p+8),total=r16(p+10);
    if(!id||!burst||burst>INT32_MAX||total<1||total>100||ix<1||ix>total)return false;
    if(!(rssi>=-200&&rssi<=0&&snr>=-40&&snr<=40))return false;
    double lat=alcance_e7(p+20),lon=alcance_e7(p+24),rlat=alcance_e7(p+28),rlon=alcance_e7(p+32);
    if(rlat< -90||rlat>90||rlon< -180||rlon>180)return false;
    if(p[36]&&(lat< -90||lat>90||lon< -180||lon>180))return false;
    char fecha[32],rxfecha[32],dest[256],body[768],latjson[32]="null",lonjson[32]="null";
    time_t now=time(NULL);
    if(now<0||(uint64_t)now>UINT32_MAX||!alcance_utc(epoch,fecha,sizeof(fecha))||!alcance_utc((uint32_t)now,rxfecha,sizeof(rxfecha)))return false;
    if(p[36]){snprintf(latjson,sizeof(latjson),"%.7f",lat);snprintf(lonjson,sizeof(lonjson),"%.7f",lon);}
    int rounded_rssi=(int)(rssi-0.5); /* Render exige entero; conservar SNR decimal */
    int z=snprintf(dest,sizeof(dest),ALCANCE_DIR "/%lu_%lu_%u.json",(unsigned long)id,(unsigned long)burst,ix);
    if(z<0||(size_t)z>=sizeof(dest))return false;
    if(access(dest,F_OK)==0)return true; /* conservar la primera recepcion pendiente */
    z=snprintf(body,sizeof(body),
        "{\"ensayo_id\":%lu,\"rafaga\":%lu,\"numero_paquete\":%u,\"paquetes_previstos\":%u,"
        "\"fecha_utc\":\"%s\",\"recibido_en\":\"%s\",\"latitud\":%s,\"longitud\":%s,"
        "\"latitud_receptor\":%.7f,\"longitud_receptor\":%.7f,\"rssi_dbm\":%d,\"snr_db\":%.3f,\"tamano_bytes\":%u}\n",
        (unsigned long)id,(unsigned long)burst,ix,total,fecha,rxfecha,latjson,lonjson,rlat,rlon,rounded_rssi,snr,(unsigned)n);
    if(z<0||(size_t)z>=sizeof(body)||!alcance_write(dest,body,(size_t)z))return false;
    printf("ALCANCE guardado id=%lu rafaga=%lu paquete=%u/%u RSSI=%d SNR=%.2f\n",(unsigned long)id,(unsigned long)burst,ix,total,rounded_rssi,snr);
    fflush(stdout);return true;
}

/* Retorna true cuando el paquete pertenece a la ruta de conversion.
   Un DATA normal de Usuario sin conflicto sigue por el codigo original.
   Si existe DATA Investigador para el mismo id, el Usuario queda en espera
   del END explicito; nunca se sube como un lote Usuario ordinario. */
static bool handle_conversion(uint8_t type,uint32_t id,const uint8_t *p,size_t n){
    if(type==DATA_USUARIO&&valid_user_data(id,p,n)){
        if(id==last_saved_id&&id!=active_id){control(ACK,id,0,1);return true;}
        if(active_id&&active_id!=id)return false;
        if(saved&&active_id==id){control(ACK,id,0,1);return true;}
        uint8_t previous[256];size_t previous_n=read_packet(id,0,previous);
        bool conflict=(active_id==id&&active_total>1)||conversion_pending(id)||
            (previous_n>=CAB&&previous[3]==DATA_GPS);
        if(!conflict)return false;
        if(!conversion_write(id,CONV_DATA,p,n)){
            fprintf(stderr,"MEMORIA: DATA en conflicto o error de persistencia id=%lu; SIN ACK\n",(unsigned long)id);
            return true;
        }
        if(!active_id){active_id=id;active_total=1;store_state();}
        last_data=time(NULL);control(ACK,id,0,1);
        if(!strcmp(action,"start")&&command_id!=confirmed_start_revision)start_ack=1;
        printf("MEMORIA: DATA Usuario provisional id=%lu\n",(unsigned long)id);
        return true;
    }
    if(type!=END||n!=CAB+3)return false;
    if(!valid_conversion_end(id,p,n))return true;
    if(id==last_saved_id&&id!=active_id){send_saved(id,last_saved_stop);return true;}
    if(active_id&&active_id!=id)return true;
    if(saved&&active_id==id){send_saved(id,stop_pending);return true;}
    uint8_t data[256];size_t z=read_packet(id,CONV_DATA,data);
    if(!valid_user_data(id,data,z))z=read_packet(id,0,data);
    if(!valid_user_data(id,data,z)){
        /* Solo falta el DATA Usuario, no los antiguos indices Investigador. */
        uint8_t nack[CAB+1];head(nack,NACK,id,0,1);nack[CAB]=1;
        printf("MEMORIA: NACK DATA Usuario id=%lu\n",(unsigned long)id);
        tx(nack,sizeof(nack));return true;
    }
    if(!conversion_write(id,CONV_DATA,data,z)||!conversion_write(id,CONV_END,p,n)){
        fprintf(stderr,"MEMORIA: error guardando conversion id=%lu; SIN SAVED\n",(unsigned long)id);
        return true;
    }
    if(!active_id){active_id=id;active_total=1;}
    /* No modificar el modo solicitado a Usuario. El END declara origen 2. */
    active_mode=2;last_data=time(NULL);store_state();
    printf("MEMORIA: conversion Investigador -> Usuario id=%lu, lista para Render\n",(unsigned long)id);
    return true;
}

static void handle_radio(void){if(digitalRead(radio.dio[0])!=1)return;struct pkt_rx_s pkt;memset(&pkt,0,sizeof(pkt));if(!received(radio.spiport,&pkt))return;if(pkt.size<CAB||pkt.payload[0]!='P'||pkt.payload[1]!='C'||pkt.payload[2]!=1)return;uint8_t type=pkt.payload[3];uint32_t id=r32(pkt.payload+4);uint16_t ix=r16(pkt.payload+8),total=r16(pkt.payload+10);printf("RX tipo=%u id=%lu ix=%u/%u RSSI=%.1f SNR=%.1f\n",type,(unsigned long)id,ix,total,pkt.rssi,pkt.snr);fflush(stdout);
if(type==DATA_ALCANCE){if(!alcance_receive(pkt.payload,pkt.size,pkt.rssi,pkt.snr))fprintf(stderr,"ALCANCE: paquete invalido o error de almacenamiento id=%lu\n",(unsigned long)id);return;}
if(type==STATS){stats_receive(pkt.payload,pkt.size);return;}
if(type==CANCEL_ACK&&pkt.size==CAB&&!strcmp(action,"cancel")&&id==command_id){cancel_ack=1;printf("CANCEL_ACK recibido\n");return;}
if(type==STOP_ACK&&pkt.size==CAB&&stop_pending&&id==active_id){stop_ack=1;printf("STOP_ACK recibido\n");return;}
if(type==12&&pkt.size==CAB&&!strcmp(action,"start")&&id==command_id&&id!=confirmed_start_revision){start_ack=1;printf("START_ACK recibido\n");return;}
if(type==END&&pkt.size==14&&id==last_saved_id&&id!=active_id){send_saved(id,last_saved_stop);return;}
if(!strcmp(action,"cancel"))return;
if(handle_conversion(type,id,pkt.payload,pkt.size))return;
if(conversion_pending(id)&&id==active_id&&(type==DATA_USUARIO||type==DATA_GPS||type==DATA_IMU||type==END))return;
if(type==DATA_USUARIO||type==DATA_GPS||type==DATA_IMU){if(pkt.size<=CAB||!id||total<1||total>MAX_FRAMES||ix>=total)return;if(type==DATA_USUARIO&&(ix!=0||total!=1))return;if(type==DATA_GPS&&ix!=0)return;if(type==DATA_IMU&&ix==0)return;if(active_id&&id!=active_id)return;if(active_total&&total!=active_total)return;if(!save_packet(id,ix,pkt.payload,pkt.size)){printf("ERROR persistencia: SIN ACK\n");return;}if(!active_id){active_id=id;active_total=total;store_state();}last_data=time(NULL);control(ACK,id,ix,total);if(!strcmp(action,"start")&&command_id!=confirmed_start_revision)start_ack=1;return;}
if(type==END&&pkt.size==14&&active_id==id&&total==active_total){int mode=pkt.payload[12],partial=pkt.payload[13];if((mode!=1&&mode!=2)||(partial!=0&&partial!=1)||ix<1||ix>150||(!partial&&ix!=150)||(partial&&ix<MIN_VENTANAS_RECUPERACION))return;if(total!=(mode==1?1:1+(ix+2)/3))return;if(active_mode&&mode!=active_mode)return;if(!save_packet(id,999,pkt.payload,pkt.size))return;end_windows=ix;end_partial=partial;end_received=1;active_mode=mode;last_data=time(NULL);store_state();printf("END recibido; datos=%d/%u\n",upload_ix,active_total);if(saved)send_saved(id,stop_pending);else send_missing();return;}}
static void run_tasks(void){time_t now=time(NULL);handle_http();if(stop_pending&&!stop_revision){if(!http_pid&&now-last_poll>=3){if(http_start(1,BASE"/api/dragino/command",NULL))last_poll=now;}return;}if(!strcmp(action,"cancel")){if(cancel_ack){if(!http_pid&&now-last_control>=5){ack_command("cancel",command_id);last_control=now;}}else if(now-last_control>=2){control(CANCEL,command_id,0,0);last_control=now;}return;}
if(stop_pending&&stop_ack&&!active_id&&!http_pid){ack_command("stop",stop_revision);stop_ack=0;return;}
if(saved&&active_id){if(now-last_saved_tx>=2)send_saved(active_id,stop_pending);if(stop_pending){if(stop_ack){finish_test();if(!http_pid)ack_command("stop",stop_revision);} }else if(now-last_data>8)finish_test();return;}
/* Render exige ambos paquetes de conversion en una misma solicitud.
   Si hay un HTTP anterior en curso, se espera su resultado. Si el END
   Investigador ya obtuvo saved:true, la ruta saved anterior tiene prioridad. */
if(!http_pid&&active_id&&now-last_upload>=1&&conversion_ready(active_id)){
    char data[600],end[600],body[1400];
    if(!make_hex(active_id,CONV_DATA,data,sizeof(data))||!make_hex(active_id,CONV_END,end,sizeof(end)))return;
    int n=snprintf(body,sizeof(body),"{\"collar_id\":\"collar-01\",\"packets\":[\"%s\",\"%s\"]}",data,end);
    if(n<0||(size_t)n>=sizeof(body))return;
    if(active_mode!=2){active_mode=2;store_state();}
    if(http_start(2,BASE"/api/dragino/uplink",body)){
        upload_count=2;upload_end=1;last_upload=now;
        printf("HTTP MEMORIA: DATA+END id=%lu\n",(unsigned long)active_id);
    }
    return;
}
int ready=ready_packets();
/* Subir 10 DATA apenas esten disponibles, sin esperar END.
   Al recibir END se sube tambien el ultimo lote incompleto.
   END solo se envia cuando todos los DATA estan confirmados. */
if(!http_pid&&active_id&&active_total&&!conversion_pending(active_id)&&now-last_upload>=1&&
   (ready==BATCH_SIZE||(end_received&&ready>0)||(end_received&&upload_ix==active_total&&all_packets()))){
    char hex[600],body[6200];
    size_t used=0;
    int count=0;
    bool is_end=end_received&&upload_ix>=active_total&&all_packets();
    used=(size_t)snprintf(body,sizeof(body),"{\"collar_id\":\"collar-01\",\"packets\":[");
    if(is_end){
        if(!make_hex(active_id,999,hex,sizeof(hex)))return;
        int n=snprintf(body+used,sizeof(body)-used,"\"%s\"",hex);
        if(n<0||(size_t)n>=sizeof(body)-used)return;
        used+=(size_t)n;
        count=1;
    }else{
        for(int ix=upload_ix;ix<active_total&&count<ready;ix++){
            if(!make_hex(active_id,ix,hex,sizeof(hex)))return;
            int n=snprintf(body+used,sizeof(body)-used,"%s\"%s\"",count?",":"",hex);
            if(n<0||(size_t)n>=sizeof(body)-used)return;
            used+=(size_t)n;
            count++;
        }
    }
    if(used+3>sizeof(body))return;
    memcpy(body+used,"]}",3);
    if(http_start(2,BASE"/api/dragino/uplink",body)){
        upload_count=count;
        upload_end=is_end;
        last_upload=now;
        printf("HTTP lote: inicio=%d cantidad=%d END=%d\n",upload_ix,count,is_end);
    }
    return;
}
if(!strcmp(action,"start")&&!active_id&&pending_mode&&now-last_control>=15){control(START,command_id,pending_mode,0);last_control=now;}
if(!strcmp(action,"start")&&start_ack&&command_id!=confirmed_start_revision&&!http_pid){ack_command("start",command_id);start_ack=0;return;}
if(!http_pid&&now-last_poll>=12){if(http_start(1,BASE"/api/dragino/command",NULL))last_poll=now;}
}
int main(int argc,char**argv){int num=argc>1?atoi(argv[1]):2;if(num!=1&&num!=2){fprintf(stderr,"Uso: %s [1|2]\n",argv[0]);return 1;}if(!config_token()){fprintf(stderr,"ERROR: token en " CONFIG "\n");return 1;}if(mkdir(DIR,0700)&&errno!=EEXIST){perror(DIR);return 1;}if(mkdir(STATS_DIR,0700)&&errno!=EEXIST){perror(STATS_DIR);return 1;}if(mkdir(ALCANCE_DIR,0700)&&errno!=EEXIST){perror(ALCANCE_DIR); /* no impedir el funcionamiento normal */}load_state();memset(&radio,0,sizeof(radio));const char*spi=num==1?RADIO1:RADIO2;if(num==1){radio.nss=15;radio.rst=8;radio.dio[0]=7;radio.dio[1]=6;}else{radio.nss=24;radio.rst=23;radio.dio[0]=22;radio.dio[1]=20;}radio.freq=915000000;radio.sf=7;radio.bw=125000;radio.cr=5;radio.power=14;radio.syncword=0x34;radio.nocrc=0;radio.prlen=8;radio.invertio=0;strcpy(radio.desc,"PIP_NATIVE");signal(SIGINT,sigstop);signal(SIGTERM,sigstop);radio.spiport=lgw_spi_open((char*)spi);if((int8_t)radio.spiport<0||!get_radio_version(&radio)){fprintf(stderr,"ERROR: SX1276/SPI\n");return 1;}setup_channel(&radio);rxlora(&radio,RXMODE_SCAN);printf("PIP Dragino integrado: radio=%d, 915 MHz SF7 BW125, HTTPS Render | STATS V1 ACTIVO | ALCANCE V1 | MEMORIA V1\n",num);fflush(stdout);while(running){handle_radio();run_tasks();usleep(10000);}if(http_pid){kill(http_pid,SIGTERM);waitpid(http_pid,NULL,0);}return 0;}
